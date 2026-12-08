#!/usr/bin/env python3
"""Frigate watcher : affiche en continu ce que les caméras voient.
Lit les nouveaux événements de l'API Frigate et imprime
`[HH:MM:SS] caméra : objet (nom reconnu si face matchée) [confiance]`.
"""
import json
import time
import urllib.request

API = "http://127.0.0.1:5000/api"
FR = "fr.json"
LABELS = {"person": "personne", "car": "voiture", "cat": "chat", "dog": "chien"}


def fetch(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.load(r)


def fmt(ev):
    cam = ev.get("camera", "?")
    label = LABELS.get(ev.get("label"), ev.get("label"))
    sub = ev.get("sub_label")  # nom reconnu par la face recognition
    score = ev.get("data", {}).get("score", 0)
    t = time.strftime("%H:%M:%S", time.localtime(ev.get("start_time", 0)))
    who = f" -> {sub}" if sub else ""
    return f"[{t}] {cam} : {label}{who} (confiance {score:.0%})"


def main():
    after = int(time.time()) - 60
    seen = set()
    print("En écoute des événements Frigate (Ctrl-C pour arrêter)…")
    while True:
        try:
            for ev in fetch(f"{API}/events?after={after}&limit=50&{FR}=1".replace("&fr.json=1", "")):
                if ev["id"] in seen:
                    continue
                seen.add(ev["id"])
                print(fmt(ev), flush=True)
            after = int(time.time()) - 5
        except Exception as e:
            print(f"(api indisponible: {e})", flush=True)
        time.sleep(10)


if __name__ == "__main__":
    main()
