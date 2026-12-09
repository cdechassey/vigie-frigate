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
    """Empreintes (256,) d'un wav 16 kHz mono — retourne la LISTE des empreintes
    partielles (fenêtres de ~2,75 s) pour un profil plus robuste, None si parole
    trop courte."""
    try:
        from resemblyzer import preprocess_wav
        wav = preprocess_wav(wav_path)
        if len(wav) < 16000:          # < 1 s de signal → inutilisable
            return None
        _, partials, _ = encoder_instance().embed_utterance(wav, return_partials=True)
        return [p for p in partials] if len(partials) else None
    except Exception as e:
        import sys
        print(f"[voix] embed KO: {str(e)[:80]}", file=sys.stderr)
        return None


def _key(nom):
    """Clé de profil insensible à la casse (Bertille = bertille)."""
    return nom.strip().casefold()


def label_event(event_id, nom, wav_path):
    """Enregistre l'attribution d'un event et consolide le profil."""
    data = _load()
    emb = embed_wav(wav_path)
    data["labels"][str(event_id)] = nom
    if emb and nom != "__bruit__":
        key = _key(nom)
        prof = data["profils"].setdefault(
            key, {"nom": nom, "embeddings": [], "events": [], "maj": 0})
        prof.setdefault("nom", nom)   # la première casse rencontrée gagne
        prof["embeddings"].extend([[float(v) for v in arr] for arr in emb])
        if str(event_id) not in prof["events"]:
            prof["events"].append(str(event_id))
        prof["maj"] = time.time()
        # garde au max 200 empreintes partielles par profil (les plus récentes)
        if len(prof["embeddings"]) > 200:
            prof["embeddings"] = prof["embeddings"][-200:]
            prof["events"] = prof["events"][-30:]
    _save(data)
    return emb is not None


def identify(wav_path):
    """(nom affiché, similarité) du meilleur profil sur la meilleure fenêtre
    partielle, ou (None, best_sim)."""
    emb = embed_wav(wav_path)
    if not emb:
        return None, 0.0
    data = _load()
    best, best_sim = None, 0.0
    for key, prof in data.get("profils", {}).items():
        refs = np.array(prof.get("embeddings", []))
        if refs.ndim != 2 or not len(refs):
            continue
        for p in emb:
            sims = np.dot(refs, p) / (np.linalg.norm(refs, axis=1) * np.linalg.norm(p) + 1e-9)
            sim = float(sims.max())
            if sim > best_sim:
                best, best_sim = prof.get("nom", key), sim
    if best_sim >= SEUIL_MATCH and best:
        return best, best_sim
    if best_sim >= SEUIL_PROBABLE and best:
        return f"{best} (probable)", best_sim
    return None, best_sim


def stats():
    data = _load()
    return {p.get("nom", key): {"n": len(p.get("embeddings", [])),
                                "maj": time.strftime('%d/%m %H:%M', time.localtime(p.get("maj", 0)))}
            for key, p in data.get("profils", {}).items()}
