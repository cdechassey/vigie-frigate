#!/usr/bin/env python3
"""Purge les faux événements license_plate (reconnus = horodatage OSD) dans Frigate."""
import json, re, time, urllib.request

API = "http://127.0.0.1:5000"

def get(url, timeout=30):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())

def delete(eid, timeout=30):
    req = urllib.request.Request(f"{API}/api/events/{eid}", method="DELETE")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status

purges, echecs, garde = 0, 0, 0
for page in range(50):
    evs = get(f"{API}/api/events?label=license_plate&limit=100&page={page}")
    if not evs:
        break
    for e in evs:
        rp = str((e.get("data") or {}).get("recognized_license_plate") or "").strip()
        # junk = tout ce qui n'est pas une plaque française valide (AA-123-AA / 123 ABC 45)
        junk = not (re.match(r"^[A-Z]{2}-\d{3}-[A-Z]{2}$", rp)
                    or re.match(r"^\d{3}\s?[A-Z]{3}\s?\d{2,3}$", rp))
        if junk:
            try:
                delete(e["id"])
                purges += 1
            except Exception:
                echecs += 1
        else:
            garde += 1
            print("GARDÉ:", e["id"], rp)
    if len(evs) < 100:
        break
print(f"purge terminée : {purges} supprimés, {garde} gardés, {echecs} échecs")
