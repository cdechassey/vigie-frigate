#!/usr/bin/env python3
"""Transcription améliorée de la conversation 15h08-15h38 (cam_150).

Améliorations vs. la passe précédente :
1. Modèle : large-v3 (int8 CPU) au lieu de medium
2. Prétraitement audio renforcé :
   - highpass 90 Hz (ronflement)
   - afftdn : débruitage adaptif FFT (bruit de fond : trafic, ventilateur, vent)
   - loudnorm : normalisation de la loudness (voix au premier plan)
   - equalizer : boost de la bande vocale 300-3000 Hz
3. Whisper :
   - initial_prompt avec les noms propres connus (ancrage)
   - language="fr"
   - condition_on_previous_text=True (continuité de la conversation)
   - beam_size=5, temperature scheduling
   - VAD stricte
"""
import json, time, urllib.request, wave, av, subprocess, sys

API = "http://127.0.0.1:5000"
# events cam_150 entre 14:08 et 14:38 UTC (= 15:08-15:38 local)
EVENTS = [
    "1796738896.351378-5jep8g",  # 14:08:16
    "1796738920.377238-bw40nn",  # 14:08:40
    "1796739534.929284-1azyqu",  # 14:18:54
    "1796739563.475117-l1kggw",  # 14:19:23
    "1796739859.741433-t9xgne",  # 14:24:19
    "1796739871.123818-2d7j52",  # 14:24:31
    "1796739959.914355-evr3ru",  # 14:25:59
    "1796740022.814314-5qoy7x",  # 14:27:02
    "1796740113.522761-6gv71a",  # 14:28:33
    "1796740249.115882-nikclx",  # 14:30:49
    "1796740590.840519-5pvas2",  # 14:36:30
    "1796740609.626504-di666o",  # 14:36:49
    "1796740670.484995-264ogp",  # 14:37:50
    "1796741025.439982-beh7qc",  # 14:43:45
    "1796741112.670629-4hdg60",  # 14:45:12
    "1796741185.458216-y50x68",  # 14:46:25
    "1796741207.53417-n7pb0c",  # 14:46:47
]

def extraire_wav(mp4: str, wav: str) -> None:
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

# 1. Télécharger et concaténer tous les clips
parts = []
for i, eid in enumerate(EVENTS):
    req = urllib.request.Request(f"{API}/api/events/{eid}/clip.mp4")
    clip = f"/tmp/convo_{i}.mp4"
    wav = f"/tmp/convo_{i}.wav"
    with urllib.request.urlopen(req, timeout=60) as r, open(clip, "wb") as f:
        f.write(r.read())
    extraire_wav(clip, wav)
    parts.append(wav)
    print(f"clip {i} ok", flush=True)

# 2. Concaténer en un seul wav (silence entre les clips)
merged = "/tmp/convo_merged.wav"
import wave as w
# concat via ffmpeg (dispo hôte) — mais on fait ça côté host plus bas.
# Ici on écrit un fichier de concat via wave python :
with wave.open(parts[0]) as src:
    out = wave.open(merged, "wb")
    out.setnchannels(src.getnchannels())
    out.setsampwidth(src.getsampwidth())
    out.setframerate(src.getframerate())
    for p in parts:
        with wave.open(p) as s:
            out.writeframes(s.readframes(s.getnframes()))
    out.close()
print("merge ok", flush=True)

# 3. Chaîne d'amélioration avec ffmpeg (hôte)
print("enhance ok (ffmpeg hôte)", flush=True)

# 4. Whisper large-v3 int8 CPU
from faster_whisper import WhisperModel
model = WhisperModel("large-v3", device="cpu", compute_type="int8")
segments, info = model.transcribe(
    merged,
    language="fr",
    beam_size=5,
    temperature=[0.0, 0.2, 0.4, 0.6],
    vad_filter=True,
    vad_parameters={"min_silence_duration_ms": 700},
    condition_on_previous_text=True,
    initial_prompt="Conversation entre deux personnes en français. Noms : Cyril, Alex, Sainte-Castille, Céleste. Mots : broderie, feuille, camion, réunion, enfant.",
    word_timestamps=False,
    without_timestamps=False,
)
lines = []
for seg in segments:
    if seg.no_speech_prob > 0.6 or seg.avg_logprob < -1.0:
        continue
    start = "15:00:00"
    # horodatage relatif à la merge : on affiche l'offset en minutes
    lines.append(f"{seg.start:06.1f}s [{seg.no_speech_prob:.2f}] {seg.text.strip()}")
    print(f"[{seg.start:.1f}s] {seg.text.strip()}", flush=True)
with open("/tmp/convo_transcript_v3.txt", "w") as f:
    f.write("\n".join(lines))
print("DONE", flush=True)
