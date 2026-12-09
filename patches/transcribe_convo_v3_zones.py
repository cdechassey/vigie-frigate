#!/usr/bin/env python3
"""Passe ciblée large-v3 sur les zones manquantes : 0-220s et 426-914s, filtres lâches."""
from faster_whisper import WhisperModel

model = WhisperModel("large-v3", device="cpu", compute_type="int8")
for debut, fin, tag in [(0, 220, "DEBUT"), (420, 914, "FIN")]:
    segments, info = model.transcribe(
        "/tmp/convo_enhanced.wav",
        language="fr",
        beam_size=5,
        temperature=[0.0, 0.2, 0.4, 0.6],
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 700},
        condition_on_previous_text=False,
        clip_timestamps=f"{debut},{fin}",
    )
    for seg in segments:
        print(f"{tag} [{seg.start:07.1f}s] nsp={seg.no_speech_prob:.2f} lp={seg.avg_logprob:.2f} | {seg.text.strip()}", flush=True)
    print(f"{tag}_DONE", flush=True)
