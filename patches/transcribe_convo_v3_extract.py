#!/usr/bin/env python3
"""Étape 1 (conteneur) : téléchargement + extraction + concat des clips 15h08-15h38."""
import json, time, urllib.request, wave, av

API = "http://127.0.0.1:5000"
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
    n = 0
    try:
        for paquet in c.demux(flux):
            try:
                trames = paquet.decode()
            except av.error.InvalidDataError:
                continue  # paquet corrompu : on saute
            for trame in trames:
                try:
                    trs = res.resample(trame)
                except (av.error.InvalidDataError, ValueError):
                    continue
                for tr in trs:
                    out.writeframes(tr.to_ndarray().tobytes())
                    n += 1
    except av.error.InvalidDataError:
        pass  # fin de flux corrompue : on garde ce qu'on a
    out.close()
    c.close()
    if n == 0:
        raise RuntimeError("audio entièrement illisible")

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

with wave.open(parts[0]) as src:
    out = wave.open("/tmp/convo_merged.wav", "wb")
    out.setnchannels(src.getnchannels())
    out.setsampwidth(src.getsampwidth())
    out.setframerate(src.getframerate())
    for p in parts:
        with wave.open(p) as s:
            out.writeframes(s.readframes(s.getnframes()))
    out.close()
print("MERGE_OK", flush=True)
