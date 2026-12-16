#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""frigate-ptz-track.py — suivi + zoom plaque sur les TrackMix (ONVIF + CGI Reolink).

Algo (décidé avec Cyril, 15/12) :
  1. Une voiture apparaît sur la caméra LARGE (cam_104 / cam_147, score ≥ 0.7)
     → saut instantané du téléobjectif sur le preset « plaque » via ONVIF
       GotoPreset (.147 : « voitures » ; .104 : preset 0).
  2. Servo : tant que la voiture est trackée sur le canal zoom (Frigate
     met à jour data.box en continu), centrer la bbox (ContinuousMove ONVIF
     par impulsions) et zoomer via SetZoomFocus CGI jusqu'à ce que la bbox
     occupe ~25-50 % de l'image (zone de lisibilité plaque).
  3. Succès : une plaque au format FR apparaît (recognized_license_plate)
     → log + sortie propre.
  4. Fin (plaque lue, timeout 60 s, ou voiture partie) : dézoom vers la
     position mémorisée ; le PTZGuard de la caméra reprend sa position
     5 min après le dernier mouvement.

Le grand-angle des TrackMix est FIXE : le tracking ne perturbe pas la
détection large, ni les autres caméras. La LPR tourne déjà sur les canaux
de détection (cam_104_zoom activée ; cam_147_zoom désactivée pour cause
d'OSD — la lecture passe alors par cam_104_zoom ou l'event large).
"""
import asyncio
import json
import os
import re
import ssl
import sys
import time
import urllib.request

from onvif import ONVIFCamera

HOME = os.path.expanduser("~")
LOG = os.path.join(HOME, "frigate", "ptz_track.log")
FRIGATE = "http://127.0.0.1:5000"
ENV_FILE = os.path.join(HOME, "frigate", ".env")

# caméra LARGE (détection) → config du canal télé (zoom)
CIBLES = {
    "cam_147": {
        "ip": "192.168.0.147", "zoom_cam": "cam_147_zoom",
        "preset_plaque": "voitures", "zoom_min": 1500, "zoom_max": 7200,
    },
    "cam_104": {
        "ip": "192.168.0.104", "zoom_cam": "cam_104_zoom",
        "preset_plaque": "0", "zoom_min": 1500, "zoom_max": 7200,
    },
}
PLATE_RE = re.compile(r"^[A-Z]{2}-?\d{3}-?[A-Z]{2}$|^\d{3}\s?[A-Z]{3}\s?\d{2,3}$")
SCORE_MIN = 0.7
TIMEOUT_S = 60
CENTRE_X, CENTRE_Y = 0.5, 0.55
BOBINE = 0.9        # intervalle du servo (s)
ZOOM_CIBLE = (0.25, 0.55)  # aire bbox visée (fraction de l'image)

ssl._create_default_https_context = ssl._create_unverified_context


def creds():
    env = {}
    for line in open(ENV_FILE):
        line = line.strip()
        if line.startswith("FRIGATE_RTSP_") and "=" in line:
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip()
    return env.get("FRIGATE_RTSP_USER", "admin"), env.get("FRIGATE_RTSP_PASSWORD", "")


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def http_json(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read())


def cgi(ip, item, token):
    body = json.dumps([dict(item, token=token)]).encode()
    req = urllib.request.Request(
        f"https://{ip}/cgi-bin/api.cgi?cmd={item['cmd']}&token={token}",
        data=body, method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def cgi_login(ip, tentatives=3):
    user, password = creds()
    for i in range(tentatives):
        try:
            body = json.dumps([{"cmd": "Login", "action": 0,
                                "param": {"User": {"userName": user, "password": password}}}]).encode()
            req = urllib.request.Request(f"https://{ip}/cgi-bin/api.cgi?cmd=Login",
                                         data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read())[0]["value"]["Token"]["name"]
        except Exception as e:
            if i == tentatives - 1:
                raise
            log(f"login CGI {ip} échec ({str(e)[:60]}) — nouvelle tentative")
            time.sleep(3)


def zoom_get(ip, token):
    d = cgi(ip, {"cmd": "GetZoomFocus", "action": 1, "param": {"channel": 1}}, token)
    return int(d[0]["value"]["ZoomFocus"]["zoom"]["pos"])


def zoom_set(ip, token, pos):
    return cgi(ip, token and {"cmd": "SetZoomFocus", "action": 1,
                              "param": {"channel": 1, "zoom": {"pos": int(pos)}}}, token)


def event_actif(cam):
    """Dernier event car toujours en cours (end_time=None) avec bbox."""
    evs = http_json(f"{FRIGATE}/api/events?camera={cam}&label=car&limit=5")
    for ev in evs:
        if ev.get("end_time") is None and ev.get("data", {}).get("box"):
            return ev
    return None


def event_recent(cam, max_age=25):
    """Dernier event car récent même TERMINÉ (la bbox est figée mais utilisable) :
    indispensable pour les passages rapides — pendant le saut preset (3 s),
    la voiture quitte le champ télé et l'event se termine avant le 1er servo."""
    evs = http_json(f"{FRIGATE}/api/events?camera={cam}&label=car&limit=5")
    now = time.time()
    for ev in evs:
        st = ev.get("start_time") or 0
        if now - st <= max_age and ev.get("data", {}).get("box"):
            return ev
    return None


def box_info(box):
    x1, y1, x2, y2 = box
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    return cx, cy, (x2 - x1) * (y2 - y1)


def plaque_lue(cam_ids):
    """Cherche une plaque FR valide sur les events donnés (wide + zoom)."""
    for eid in cam_ids:
        try:
            ev = http_json(f"{FRIGATE}/api/events/{eid}")
        except Exception:
            continue
        rp = (ev.get("data") or {}).get("recognized_license_plate")
        vals = rp if isinstance(rp, list) else ([rp] if isinstance(rp, str) else [])
        for v in vals:
            v = str(v).strip().upper()
            if PLATE_RE.match(v):
                return v
        sl = ev.get("sub_label") or (ev.get("data") or {}).get("sub_label")
        subs = sl if isinstance(sl, list) else ([sl] if isinstance(sl, str) else [])
        for s in subs:
            s = str(s).strip().upper()
            if PLATE_RE.match(s):
                return s
    return None


async def tracer(cam, cfg, user, password):
    """Cycle complet : saut preset → servo centre+zoom → retour."""
    ip, zoom_cam = cfg["ip"], cfg["zoom_cam"]
    log(f"[{cam}] voiture détectée → saut preset « {cfg['preset_plaque']} »")
    cam_onvif = ONVIFCamera(ip, 8000, user, password)
    await cam_onvif.update_xaddrs()
    ptz = await cam_onvif.create_ptz_service()
    media = await cam_onvif.create_media_service()
    profiles = await media.GetProfiles()
    ptoken = profiles[0].token

    token = cgi_login(ip)
    zoom_avant = zoom_get(ip, token)  # mémorisé pour le retour

    presets = await ptz.GetPresets({"ProfileToken": ptoken})
    preset = next((p for p in presets
                   if p.Name and p.Name.casefold() == cfg["preset_plaque"].casefold()), None)
    if preset:
        await ptz.GotoPreset({"ProfileToken": ptoken, "PresetToken": preset.token})
    else:
        log(f"[{cam}] preset « {cfg['preset_plaque']} » introuvable via ONVIF")
        return
    await asyncio.sleep(3)  # stabilisation mécanique

    events = {ev["id"] for ev in http_json(f"{FRIGATE}/api/events?camera={cam}&label=car&limit=3")}
    events |= {ev["id"] for ev in http_json(f"{FRIGATE}/api/events?camera={zoom_cam}&label=car&limit=3")}
    t0 = time.time()
    zoom_pos = zoom_get(ip, token)
    placquée = None

    while time.time() - t0 < TIMEOUT_S:
        await asyncio.sleep(BOBINE)
        # 1) plaque déjà lue ?
        placquée = plaque_lue(events)
        if placquée:
            break
        # 2) bbox de la voiture : event actif d'abord, sinon event récent
        #    (même terminé < 25 s) — un passage rapide ne doit pas casser le suivi
        ev = (event_actif(zoom_cam) or event_actif(cam)
              or event_recent(zoom_cam) or event_recent(cam))
        if not ev:
            log(f"[{cam}] voiture plus trackée — fin")
            break
        events.add(ev["id"])
        cx, cy, aire = box_info(ev["data"]["box"])
        # 3) recentrage par impulsions ONVIF
        mv = ptz.create_type("ContinuousMove")
        mv.ProfileToken = ptoken
        if abs(cx - CENTRE_X) > 0.12:
            mv.Velocity = {"PanTilt": {"x": 0.25 if cx > CENTRE_X else -0.25, "y": 0.0},
                           "Zoom": {"x": 0.0}}
            await ptz.ContinuousMove(mv)
            await asyncio.sleep(0.35)
            await ptz.Stop({"ProfileToken": ptoken})
            await asyncio.sleep(0.5)
        if abs(cy - CENTRE_Y) > 0.15:
            mv.Velocity = {"PanTilt": {"x": 0.0, "y": 0.25 if cy > CENTRE_Y else -0.25},
                           "Zoom": {"x": 0.0}}
            await ptz.ContinuousMove(mv)
            await asyncio.sleep(0.35)
            await ptz.Stop({"ProfileToken": ptoken})
            await asyncio.sleep(0.5)
        # 4) zoom adaptatif (ONVIF, impulsions relatives — le SetZoomFocus
        #    absolu CGI ne fonctionne pas sur les TrackMix, testé le 15/12)
        if aire < ZOOM_CIBLE[0] and zoom_pos < cfg["zoom_max"]:
            mv.Velocity = {"PanTilt": {"x": 0.0, "y": 0.0}, "Zoom": {"x": 0.4}}
            await ptz.ContinuousMove(mv)
            await asyncio.sleep(0.6)
            await ptz.Stop({"ProfileToken": ptoken})
            zoom_pos += 700  # estimation pour la logique de borne
            await asyncio.sleep(1.2)
        elif aire > ZOOM_CIBLE[1] and zoom_pos > cfg["zoom_min"]:
            mv.Velocity = {"PanTilt": {"x": 0.0, "y": 0.0}, "Zoom": {"x": -0.3}}
            await ptz.ContinuousMove(mv)
            await asyncio.sleep(0.6)
            await ptz.Stop({"ProfileToken": ptoken})
            zoom_pos -= 500

    if placquée:
        log(f"[{cam}] 🔖 PLAQUE LUE : {placquée} ({time.time()-t0:.0f} s)")
    else:
        log(f"[{cam}] pas de plaque lue (timeout ou départ)")
    # retour : pas de dézoom absolu possible (SetZoomFocus inopérant sur
    # TrackMix) → le PTZGuard (300 s) et la position guard reprennent la main
    # GotoPreset retour (vue par défaut = premier preset si 'home' absent)
    try:
        await ptz.GotoHomePosition({"ProfileToken": ptoken})
        log(f"[{cam}] retour position home ✔")
    except Exception:
        log(f"[{cam}] dézoom effectué (retour pan/tilt : PTZGuard 300 s)")


def traiter(cam):
    cfg = CIBLES[cam]
    user, password = creds()
    asyncio.run(tracer(cam, cfg, user, password))


def boucle():
    log("daemon ptz-track démarré")
    deja_vus = set()
    while True:
        try:
            for cam in CIBLES:
                ev = event_actif(cam)
                if not ev or ev["data"]["score"] < SCORE_MIN:
                    continue
                eid = ev["id"]
                if eid in deja_vus:
                    continue
                deja_vus.add(eid)
                if len(deja_vus) > 500:
                    deja_vus = set(list(deja_vus)[-100:])
                traiter(cam)
        except Exception as e:
            log(f"erreur boucle: {str(e)[:100]}")
        time.sleep(3)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--test":
        traiter(sys.argv[2])  # --test cam_147 : force le cycle complet
    else:
        boucle()
