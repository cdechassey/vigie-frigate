#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Profils statistiques de ré-identification (voitures, personnes).
Fonde chaque événement dans une grappe : similarité visuelle (embeddings Frigate)
+ attributs cumulés (couleurs, plaques, visages, cams, heures). Persistant JSON.
"""
import json
import re
import time
import urllib.request
from collections import Counter

import os

HOME = os.path.expanduser("~")
STORE = f"{HOME}/frigate/profils.json"
LOG = f"{HOME}/frigate/profils.log"
SEUIL = 0.09  # distance embedding max (calibré 08/12 : même voiture 0.03-0.04, autres 0.10+)

COULEURS = ["bleu", "noir", "gris", "blanc", "rouge", "vert", "jaune",
            "orange", "marron", "beige", "sombre", "foncé", "foncée", "clair",
            "argenté", "grise", "bleue", "noire", "blanche", "verte"]


def _get(url, key=None):
    req = urllib.request.Request(url)
    if key:
        req.add_header("x-api-key", key)
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read().decode())


def _charger():
    try:
        with open(STORE) as f:
            return json.load(f)
    except Exception:
        return {"profiles": [], "event_map": {}}


def _sauver(d):
    try:
        with open(STORE, "w") as f:
            json.dump(d, f, ensure_ascii=False)
    except Exception:
        pass


def _prochain_id(d, prefixe):
    return f"{prefixe}#{len(d['profiles']) + 1}"


def maj(ev_id, label, cam, desc, plate, face, api_key=None, now=None):
    """Rattache l'événement à un profil (existant ou nouveau).
    Retourne (ligne_brief, profil_dict) ou (None, None)."""
    if now is None:
        now = time.time()
    d = _charger()
    sim = []
    try:
        sim = _get(f"http://127.0.0.1:5000/api/events/search"
                   f"?event_id={ev_id}&search_type=similarity&limit=8", api_key) or []
    except Exception as e:
        print(f"[profils] similarité KO: {str(e)[:80]}", file=__import__("sys").stderr)
    # meilleur candidat : autre événement, même label, distance sous seuil
    best = None
    for e in sim:
        if e.get("id") == ev_id or e.get("label") != label:
            continue
        dist = e.get("search_distance")
        if dist is None:
            continue
        if dist <= SEUIL:
            best = (e, dist)
            break
    pid = d["event_map"].get(best[0]["id"]) if best else None
    profil = next((p for p in d["profiles"] if p["id"] == pid), None)
    created = profil is None
    if created:
        prefixe = "V" if label == "car" else ("P" if label == "person" else "O")
        profil = {
            "id": _prochain_id(d, prefixe),
            "label": label,
            "nb_vues": 0,
            "premiere_vue": now,
            "derniere_vue": now,
            "cams": Counter(),
            "heures": Counter(),
            "couleurs": Counter(),
            "plaques": set(),
            "visages": set(),
            "ref_event": ev_id,
        }
        d["profiles"].append(profil)
    if best:
        d["event_map"][best[0]["id"]] = profil["id"]
        if created:
            # adoption du jumeau visuel (événement ancien jamais profilé)
            profil["nb_vues"] += 1
            profil["cams"][best[0].get("camera", "?")] += 1
            t_b = best[0].get("start_time", now)
            profil["premiere_vue"] = min(profil["premiere_vue"], t_b)
            profil["derniere_vue"] = max(profil["derniere_vue"], t_b)
    d["event_map"][ev_id] = profil["id"]
    # cumul des attributs
    profil["nb_vues"] += 1
    profil["derniere_vue"] = now
    profil["cams"][cam] += 1
    profil["heures"][time.strftime("%H", time.localtime(now))] += 1
    if desc:
        # âge estimé : tranches « 35-45 ans » / « ~40 ans »
        for a, b in re.findall(r"(\d{1,2})\s*(?:-|à|–)\s*(\d{1,2})\s*ans", desc, re.I):
            profil.setdefault("ages", []).append((int(a) + int(b)) / 2)
        for a in re.findall(r"[~≈]\s*(\d{1,2})\s*ans", desc, re.I):
            profil.setdefault("ages", []).append(int(a))
        if profil.get("ages"):
            med = sorted(profil["ages"])[len(profil["ages"]) // 2]
            profil["age_estime"] = f"~{int(round(med / 5.0) * 5)} ans"
        # couleurs du sujet seulement (pas du décor)
        _sujets = (r"voiture|véhicule|camion|utilitaire|break|suv|4x4|"
                   "personne|homme|femme|enfant|individu|sujet")
        for c in COULEURS:
            for m in re.finditer(rf"\b{c}s?\b", desc, re.I):
                ct = desc[max(0, m.start() - 60):m.end() + 60]
                if re.search(_sujets, ct, re.I):
                    racine = c.rstrip("e")
                    profil["couleurs"][{"blanch": "blanc"}.get(racine, racine)] += 1
                    break
        # surnom plausible : « Sujet : Golf bleu foncé — âge... » ou déduit
        if not profil.get("surnom"):
            m_s = re.search(r"Sujet\s*:\s*([^\n—.;]{3,40})", desc)
            surnom = m_s.group(1).strip().strip(", ") if m_s else None
            if not surnom and label == "car":
                m_mod = re.search(r"(Golf|Clio|Mégane|Twingo|Kangoo|Berlingo|"
                                  "Polo|Passat|Scenic|Partner|4x4|SUV|utilitaire|"
                                  "camionnette|berline|break|tracteur|remorque|camion)",
                                  desc, re.I)
                coul = next((c for c in COULEURS
                             if re.search(rf"\b{c}s?\b", desc, re.I)), None)
                if m_mod:
                    surnom = m_mod.group(1).capitalize()
                elif coul:
                    surnom = f"Véhicule {coul}"
            if surnom:
                profil["surnom"] = surnom
    if plate:
        profil["plaques"].add(plate)
    if face:
        profil["visages"].add(face)
    for k in ("cams", "heures", "couleurs"):
        profil[k] = dict(profil[k])
    profil["plaques"] = sorted(profil["plaques"])
    profil["visages"] = sorted(profil["visages"])
    _sauver(d)
    # ligne brief : identité + fréquentation
    conf = ("établi" if profil["nb_vues"] >= 3 else
            "probable" if best and best[1] < 0.15 else "nouveau")
    col = ", ".join(c for c, _ in Counter(profil["couleurs"]).most_common(2))
    surnom = profil.get("surnom") or col or None
    age = f", {profil['age_estime']}" if profil.get("age_estime") else ""
    ident = (face or plate or (f"{surnom}{age}" if surnom else "inconnu"))
    ligne = (f"👤 Profil {profil['id']}"
             + (f" « {surnom} »" if surnom else "")
             + f" ({face or col or 'inconnu'}{age}, {conf}) — "
             f"{profil['nb_vues']}ᵉ vue")
    try:
        with open(LOG, "a") as f:
            f.write(f"{time.strftime('%d/%m %H:%M')} {ev_id} {label} "
                    f"dist={round(best[1], 3) if best else '-'} "
                    f"{profil['id']} {conf}\n")
    except Exception:
        pass
    return ligne, profil


def enrich(ev_id, attrs, api_key=None):
    """⚡ Caractérisation fine : fusionne les attributs CLIP dans le profil
    (vote majoritaire multi-vues). attrs = dict {attribut: valeur ou None}.
    Retourne le consensus courant ou None."""
    d = _charger()
    pid = d["event_map"].get(ev_id)
    if not pid:
        return None
    profil = next((p for p in d["profiles"] if p["id"] == pid), None)
    if not profil:
        return None
    votes = profil.setdefault("attributs_votes", {})
    for k, v in (attrs or {}).items():
        if not v:
            continue
        votes.setdefault(k, {})
        votes[k][v] = votes[k].get(v, 0) + 1
    profil["attributs"] = {k: max(v.items(), key=lambda x: x[1])[0]
                           for k, v in votes.items()}
    _sauver(d)
    return profil["attributs"]


if __name__ == "__main__":
    import sys
    d = _charger()
    for p in d["profiles"]:
        print(f"{p['id']:6s} {p['label']:7s} {p['nb_vues']:3d} vues  "
              f"cams={dict(p.get('cams', {}))}")
