#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Transcription de tous les clips audio de la journée (replay, CPU)."""
import json
import os
import subprocess
import time
import urllib.request
import wave

import numpy as np
from faster_whisper import WhisperModel

OUT = "/media/frigate/transcriptions_jour.jsonl"
KEY = ""
try:
    for line in open("/config/.env"):
        if line.startswith("FRIGATE_API_KEY="):
            KEY = line.split("=", 1)[1].strip()
except FileNotFoundError:
    pass

API = "http://127.0.0.1:5000"

with urllib.request.urlopen(f"{API}/api/events?limit=500&include_thumbnails=0") as r:
    evs = json.loads(r.read())
day0 = time.mktime(time.strptime("2026-12-08", "%Y-%m-%d"))
sel = [e for e in evs
       if day0 <= e["start_time"] < day0 + 86400
       and e["camera"] in ("cam_104", "cam_106", "cam_147", "cam_150")
       and e.get("has_clip")]
sel.sort(key=lambda x: x["start_time"])

done = set()
if os.path.exists(OUT):
    for line in open(OUT):
        try:
            done.add(json.loads(line)["event_id"])
        except Exception:
            pass

model = WhisperModel("small", device="cpu", compute_type="int8",
                     download_root="/config/model_cache/whisper")

import av

def extraire_wav(mp4: str, wav: str) -> None:
    """Décode l'audio AAC → wav 16 kHz mono via PyAV (pas de binaire ffmpeg)."""
    c = av.open(mp4)
    flux = next((s for s in c.streams if s.type == "audio"), None)
    if flux is None:
        c.close()
        raise RuntimeError("pas de piste audio")
    res = av.AudioResampler(format="s16", layout="mono", rate=16000)
    out = wave.open(wav, "wb")
    out.setnchannels(1)
    out.setsampwidth(2)
    out.setframerate(16000)
    for paquet in c.demux(flux):
        for trame in paquet.decode():
            for tr in res.resample(trame):
                out.writeframes(tr.to_ndarray().tobytes())
    out.close()
    c.close()

for e in sel:
    eid = e["id"]
    if eid in done:
        continue
    debut = time.strftime("%H:%M:%S", time.localtime(e["start_time"]))
    try:
        req = urllib.request.Request(f"{API}/api/events/{eid}/clip.mp4")
        req.add_header("x-api-key", KEY)
        clip = "/tmp/tv_clip.mp4"
        wav = "/tmp/tv_clip.wav"
        with urllib.request.urlopen(req, timeout=60) as r, open(clip, "wb") as f:
            f.write(r.read())
        extraire_wav(clip, wav)
        w = wave.open(wav)
        n = w.getnframes()
        x = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32)
        w.close()
        rms = float(np.sqrt(np.mean(x ** 2))) if n else 0.0
        segments, _ = model.transcribe(wav, language="fr", vad_filter=True,
                                       vad_parameters={"min_silence_duration_ms": 500})
        text = " | ".join(s.text.strip() for s in segments)
        row = {"event_id": eid, "cam": e["camera"], "label": e["label"],
               "h": debut, "rms": round(rms), "text": text}
        with open(OUT, "a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as ex:
        with open(OUT, "a") as f:
            f.write(json.dumps({"event_id": eid, "cam": e["camera"], "h": debut,
                                "error": str(ex)[:120]}, ensure_ascii=False) + "\n")
    finally:
        for p in ("/tmp/tv_clip.mp4", "/tmp/tv_clip.wav"):
            if os.path.exists(p):
                os.remove(p)

print("TERMINE")
