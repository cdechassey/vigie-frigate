"""Identification des voix : empreintes resemblyzer + profils persistants.

Données : ~/frigate/voix_profils.json
  profils: {nom: {embeddings: [[256], ...], events: [id...], maj: ts}}
  labels : {event_id: nom | "__bruit__"}

Seuil : cosinus ≥ 0.70 → match ; ≥ 0.55 → "probable" ; sinon inconnu.
"""
import json
import os
import time

import numpy as np

PROFILS_PATH = "/home/cyril/frigate/voix_profils.json"
_ENCODER = None

SEUIL_MATCH = 0.70
SEUIL_PROBABLE = 0.55


def _load():
    try:
        with open(PROFILS_PATH) as f:
            return json.load(f)
    except Exception:
        return {"profils": {}, "labels": {}}


def _save(data):
    tmp = PROFILS_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, PROFILS_PATH)


def encoder_instance():
    """VoiceEncoder singleton (chargé au premier appel, ~2 s)."""
    global _ENCODER
    if _ENCODER is None:
        from resemblyzer import VoiceEncoder
        _ENCODER = VoiceEncoder("cpu")
    return _ENCODER


def embed_wav(wav_path):
    """Empreinte (256,) d'un wav 16 kHz mono, None si parole trop courte."""
    try:
        from resemblyzer import preprocess_wav
        wav = preprocess_wav(wav_path)
        if len(wav) < 16000:          # < 1 s de signal → inutilisable
            return None
        return encoder_instance().embed_utterance(wav)
    except Exception as e:
        import sys
        print(f"[voix] embed KO: {str(e)[:80]}", file=sys.stderr)
        return None


def label_event(event_id, nom, wav_path):
    """Enregistre l'attribution d'un event et consolide le profil."""
    data = _load()
    emb = embed_wav(wav_path)
    data["labels"][str(event_id)] = nom
    if emb is not None and nom != "__bruit__":
        prof = data["profils"].setdefault(nom, {"embeddings": [], "events": [], "maj": 0})
        prof["embeddings"].append([round(float(x), 5) for x in emb])
        prof["events"].append(str(event_id))
        prof["maj"] = time.time()
        # garde au max 30 empreintes par profil (les plus récentes)
        if len(prof["embeddings"]) > 30:
            prof["embeddings"] = prof["embeddings"][-30:]
            prof["events"] = prof["events"][-30:]
    _save(data)
    return emb is not None


def identify(wav_path):
    """(nom, similarité) du meilleur profil, ou (None, best_sim)."""
    emb = embed_wav(wav_path)
    if emb is None:
        return None, 0.0
    data = _load()
    best, best_sim = None, 0.0
    for nom, prof in data.get("profils", {}).items():
        for ref in prof.get("embeddings", []):
            sim = float(np.dot(emb, np.array(ref)) /
                        (np.linalg.norm(emb) * np.linalg.norm(ref) + 1e-9))
            if sim > best_sim:
                best, best_sim = nom, sim
    if best_sim >= SEUIL_MATCH and best:
        return best, best_sim
    if best_sim >= SEUIL_PROBABLE and best:
        return f"{best} (probable)", best_sim
    return None, best_sim


def stats():
    data = _load()
    return {nom: {"n": len(p.get("embeddings", [])),
                  "maj": time.strftime('%d/%m %H:%M', time.localtime(p.get("maj", 0)))}
            for nom, p in data.get("profils", {}).items()}
