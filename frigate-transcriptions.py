#!/usr/bin/python3
"""frigate-transcriptions.py — aspire toutes les transcriptions live de Frigate
(sujet MQTT frigate/+/audio/transcription) vers Hindsight, même hors événement.
"""
import json, subprocess, sys, time

sys.path.insert(0, "/home/cyril/frigate")
import importlib.util
_spec = importlib.util.spec_from_file_location("fa", "/home/cyril/frigate/frigate-alerts.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

LOG = "/home/cyril/frigate/transcriptions.log"

def on_line(line):
    try:
        topic, payload = line.split(" ", 1)
    except ValueError:
        return
    cam = topic.split("/")[1] if "/" in topic else topic
    text = payload.strip()
    if not text or text.lower() in ("idle", "", "(null)", "none"):
        return
    ts = time.time()
    heure = time.strftime("%d/%m/%Y %Hh%M", time.localtime(ts))
    fiche = (f"🗣️ Transcription audio — caméra {cam}, le {heure} :\n{text}\n"
             f"(hors événement : parole ou son capté en continu, transcription live)")
    try:
        _mod.hindsight_store(_mod.load_env_secrets(), fiche, cam, "transcription", 0)
        with open(LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{cam}] {text}\n")
        print(f"[transcriptions] {cam}: {text[:60]}", flush=True)
    except Exception as e:
        print(f"[transcriptions] hindsight KO: {str(e)[:60]}", file=sys.stderr)

cmd = ["mosquitto_sub", "-h", "127.0.0.1", "-t", "frigate/+/audio/transcription", "-v"]
proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
print("[transcriptions] abonné à frigate/+/audio/transcription", flush=True)
for line in proc.stdout:
    if line.strip():
        on_line(line.strip())
