#!/usr/bin/env python3
"""Watchdog indépendant des alertes caméras — le filet de sécurité « une fois pour toutes ».

Toutes les 10 min (timer systemd, root) :
1. Compare les événements Frigate terminés (>15 min) à la piste d'audit
   (audit_trail.jsonl tenue par frigate-alerts.py). Tout événement SANS trace
   = il a échappé au pipeline → 🚨 envoyé sur Telegram + marqué.
2. Vérifie que frigate-alerts.service est actif → le relance sinon + ⚠️.
3. Vérifie que l'API Frigate répond → ⚠️ après 3 échecs consécutifs.
Ratelimit : max 1 message de santé / 30 min.
"""
import json, os, subprocess, sys, time, urllib.request

API = "http://127.0.0.1:5000"
HOME = "/home/cyril"
TRAIL = f"{HOME}/frigate/audit_trail.jsonl"
STATE_PATH = f"{HOME}/frigate/audit_state.json"
SKIP_LABELS = {"license_plate"}   # bruit LPR filtré par design : jamais audité
GRACE_S = 900          # on n'audite que les events terminés depuis > 15 min
WINDOW_S = 7200        # fenêtre scrutée à chaque passage
HEALTH_COOLDOWN = 1800

def load_env():
    env = {}
    for line in open(f"{HOME}/.hermes/.env"):
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.strip().split("=", 1)
            env[k] = v
    return env

def telegram(env, text, silent=True):
    token = env.get("HERMES_TELEGRAM_BOT_TOKEN") or env.get("TELEGRAM_BOT_TOKEN")
    chat = env.get("TELEGRAM_HOME_CHANNEL")
    if not token or not chat:
        return False
    data = json.dumps({"chat_id": chat, "text": text[:3900],
                       "disable_notification": "true" if silent else "false"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                 data=data, headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=15)
        return True
    except Exception as e:
        print(f"[watchdog] telegram KO: {e}", file=sys.stderr)
        return False

def load_state():
    try:
        return json.load(open(STATE_PATH))
    except Exception:
        return {}

def save_state(s):
    json.dump(s, open(STATE_PATH, "w"))

def main():
    env = load_env()
    st = load_state()
    now = time.time()

    # ── 1. santé watcher ──
    r = subprocess.run(["systemctl", "is-active", "frigate-alerts.service"],
                       capture_output=True, text=True)
    if r.stdout.strip() != "active":
        subprocess.run(["systemctl", "start", "frigate-alerts.service"])
        if now - st.get("last_watcher_alert", 0) > HEALTH_COOLDOWN:
            telegram(env, "⚠️ WATCHDOG — frigate-alerts.service était INACTIF "
                          f"({r.stdout.strip()}) à {time.strftime('%H:%M')} ; "
                          "relancé. Les événements de la période seront rattrapés "
                          "au prochain passage de l'auditeur.")
            st["last_watcher_alert"] = now

    # ── 2. santé Frigate ──
    try:
        urllib.request.urlopen(f"{API}/api/stats", timeout=8)
        st["frigate_ko"] = 0
    except Exception as e:
        st["frigate_ko"] = st.get("frigate_ko", 0) + 1
        if st["frigate_ko"] >= 3 and now - st.get("last_frigate_alert", 0) > HEALTH_COOLDOWN:
            telegram(env, f"⚠️ WATCHDOG — Frigate injoignable ({st['frigate_ko']}e échec, "
                          f"{str(e)[:60]}) à {time.strftime('%H:%M')}. Aucune détection "
                          "n'est possible tant qu'il est down.")
            st["last_frigate_alert"] = now

    # ── 3. rattrapage des événements non notifiés ──
    trail = set()
    if os.path.exists(TRAIL):
        for l in open(TRAIL):
            try:
                trail.add(json.loads(l).get("id"))
            except Exception:
                pass
    try:
        evs = json.loads(urllib.request.urlopen(
            f"{API}/api/events?after={int(now - WINDOW_S)}&limit=100", timeout=15).read())
    except Exception:
        evs = []
    manquants = []
    for e in evs:
        eid = e.get("id")
        end = e.get("end_time")
        if not end or now - end < GRACE_S:
            continue
        if e.get("label") in SKIP_LABELS:
            continue
        if eid in trail or eid in st.get("checked", {}):
            continue
        manquants.append(e)
        st.setdefault("checked", {})[eid] = now
    if manquants:
        manquants.sort(key=lambda e: e.get("start_time", 0))
        lignes = "\n".join(
            f"  {time.strftime('%H:%M', time.localtime(e['start_time']))} — "
            f"{e['camera']} : {e['label']} ({int((e.get('data') or {}).get('score', 0)*100)} %)"
            for e in manquants[:12])
        telegram(env, f"🚨 WATCHDOG — {len(manquants)} événement(s) NON notifié(s) "
                      f"(watcher mort ou filtre trop large) :\n{lignes}")
        with open(TRAIL, "a") as f:
            for e in manquants:
                f.write(json.dumps({"id": e.get("id"), "cam": e.get("camera"),
                                    "label": e.get("label"), "action": "audit_rattrape",
                                    "t": now, "start": e.get("start_time")}) + "\n")
        # le watcher (user cyril) doit toujours pouvoir écrire dans la piste
        import pwd
        try:
            pw = pwd.getpwnam("cyril")
            os.chown(TRAIL, pw.pw_uid, pw.pw_gid)
        except Exception:
            pass

    # ── 4. purge des états ──
    if len(st.get("checked", {})) > 500:
        st["checked"] = {k: v for k, v in st["checked"].items() if now - v < 172800}
    if os.path.exists(TRAIL):
        lines = open(TRAIL).readlines()
        if len(lines) > 4000:
            cutoff = now - 172800
            keep = [l for l in lines
                    if not l.strip() or json.loads(l).get("t", 0) > cutoff]
            open(TRAIL, "w").writelines(keep[-4000:])
    save_state(st)
    print(f"[watchdog] ok — {len(manquants)} rattrapé(s), trail={len(trail)} traces")

if __name__ == "__main__":
    main()
