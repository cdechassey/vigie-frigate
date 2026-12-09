#!/usr/bin/env python3
"""Étape 2 (conteneur) : whisper large-v3 int8 CPU sur l'audio amélioré."""
from faster_whisper import WhisperModel

model = WhisperModel("large-v3", device="cpu", compute_type="int8")
segments, info = model.transcribe(
    "/tmp/convo_enhanced.wav",
    language="fr",
    beam_size=5,
    temperature=[0.0, 0.2, 0.4, 0.6],
    vad_filter=True,
    vad_parameters={"min_silence_duration_ms": 700},
    condition_on_previous_text=True,
    initial_prompt="Conversation entre deux personnes en français. Noms : Cyril, Alex, Sainte-Castille, Céleste. Mots : broderie, feuille, camion, réunion, enfant.",
    word_timestamps=False,
)
lines = []
for seg in segments:
    if seg.no_speech_prob > 0.6 or seg.avg_logprob < -1.0:
        continue
    lines.append(f"[{seg.start:07.1f}s] {seg.text.strip()}")
    print(f"[{seg.start:07.1f}s] {seg.text.strip()}", flush=True)
with open("/tmp/convo_transcript_v3.txt", "w") as f:
    f.write("\n".join(lines))
print("DONE", flush=True)
