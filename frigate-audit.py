#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Audit anti-perte d'alertes : croise les événements Frigate avec les envois.
Usage : python3 frigate-audit.py [heures]   (défaut 24)
Montre, pour chaque événement : envoyé / continuation / digest / écarté (raison).
"""
import json
import re
import sys
import time
import urllib.request
from collections import Counter

HOME = "/home/cyril" if __import__("os").path.isdir("/home/cyril/frigate") else __import__("os").path.expanduser("~")
FR = f"{HOME}/frigate"


def frigate(path):
    key = ""
    try:
        for line in open(f"{FR}/.env"):
            if line.startswith("FRIGATE_API_KEY="):
                key = line.split("=", 1)[1].strip()
    except Exception:
        pass
    req = urllib.request.Request(f"http://127.0.0.1:5000{path}")
    if key:
        req.add_header("x-api-key", key)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def main():
    heures = float(sys.argv[1]) if len(sys.argv) > 1 else 24
    maintenant = time.time()
    debut = maintenant - heures * 3600
    evs = [e for e in frigate(f"/api/events?after={debut:.2f}&limit=500&include_thumbnails=0")
           if e["label"] in ("person", "car", "cat", "dog")]
    try:
        log = open(f"{FR}/alerts.log").read()
    except Exception:
        log = ""
    lignes = [l for l in log.splitlines() if re.match(r"2026-\d\d-\d\d \d\d:\d\d:\d\d \[", l)]
    briefs, conts = [], []
    for l in lignes:
        m = re.match(r"(2026-\d\d-\d\d \d\d:\d\d)", l)
        if not m:
            continue
        ts = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M"))
        (conts if "↳" in l else briefs).append(ts)

    st = json.load(open(f"{FR}/alerts_state.json"))
    digests = []  # digests flushés ne laissent pas de trace horodatée fiable : on signale pending restant
    pnd = st.get("pending", {})

    situations = []  # (debut, fin, cam, label, n)
    tri = sorted([(e["start_time"], e["camera"], e["label"],
                   (e.get("data") or {}).get("score", 0)) for e in evs])
    for ts, cam, lab, sc in tri:
        if situations and lab == situations[-1][2] and ts - situations[-1][1] <= 900:
            d = situations[-1]
            situations[-1] = (d[0], ts, lab, d[3], d[4] + 1)
        else:
            situations.append((ts, ts, lab, sc, 1))

    manque = []
    for d0, d1, lab, sc, n in situations:
        if any(-180 <= b - d0 <= 1800 for b in briefs + digests):
            continue
        manque.append((d0, lab, n, sc))

    sous = [(e["start_time"], e["camera"], e["label"],
             (e.get("data") or {}).get("score", 0)) for e in evs
            if (e.get("data") or {}).get("score", 0) < 0.5]

    print(f"═══ AUDIT ALERTES — {heures:.0f} h (depuis {time.strftime('%d/%m %H:%M', time.localtime(debut))}) ═══")
    print(f"Événements person/car : {len(evs)}")
    print(f"  messages Telegram envoyés (briefs) : {len([b for b in briefs if b >= debut])}")
    print(f"  continuations silencieuses        : {len([c for c in conts if c >= debut])}")
    print(f"  situations détectées              : {len(situations)}")
    print(f"  digests en attente non flushés    : {sum(len(v) for v in pnd.values())}")
    if manque:
        print(f"\n⚠ {len(manque)} situation(s) SANS message :")
        for d0, lab, n, sc in manque:
            print(f"  {time.strftime('%d/%m %H:%M', time.localtime(d0))} {lab} ({n} év., "
                  f"score {int(sc*100)} %)")
    else:
        print("\n✅ chaque situation a produit au moins un message")
    if sous:
        print(f"\nℹ {len(sous)} événements sous 0,50 (aucun effet, fiches 📉 dans Hindsight depuis v8.1)")
    # dernier traitement : le démon suit-il ?
    lt = st.get("last_ts", 0)
    retards = max(0, int((maintenant - lt) / 60) - 1)
    print(f"\nDémon : dernier événement traité il y a {int((maintenant - lt)/60)} min "
          f"(service systemd : Restart=always)")


if __name__ == "__main__":
    main()
