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


def segmenter(wav_path, seuil=0.70):
    """Diarisation simple : VAD webrtcvad → fenêtres de 2 s → clustering par
    locuteur (cosinus ≥ seuil) → fusion des fenêtres consécutives.
    Retourne [{s, e, v, emb}] — s/e en secondes sur la timeline du wav original,
    v = indice de locuteur, emb = empreinte moyenne normalisée du segment."""
    try:
        import webrtcvad
        import librosa
        wav, sr = librosa.load(wav_path, sr=16000, mono=True)
        if len(wav) < 16000:
            return []
        # --- VAD : fenêtres de 30 ms parlées
        vad = webrtcvad.Vad(3)
        win = int(sr * 0.03)
        flags = [vad.is_speech((np.clip(wav[i:i + win], -1, 1) *
                                32767).astype(np.int16).tobytes(), sr)
                 for i in range(0, len(wav) - win + 1, win)]
        # lissage : fenêtre parlée si ≥ 1 des 2 voisines parlée (léger étirement)
        smooth = [any(flags[max(0, i - 1):i + 2]) for i in range(len(flags))]
        # --- fenêtres d'analyse de 2 s sur les zones parlées
        windows = []
        i = 0
        while i < len(smooth):
            if smooth[i]:
                s = i * win
                e = min(len(wav), (i + 66) * win)   # ~2 s
                if e - s >= 0.8 * sr:
                    windows.append((s, e))
                i += 66
            else:
                i += 1
        if not windows:
            return []
        enc = encoder_instance()
        clusters = []   # {'centroid': vecteur L2-normé, 'members': [emb]}
        brute = []
        for s, e in windows:
            emb = enc.embed_utterance(wav[s:e])
            emb = emb / (np.linalg.norm(emb) + 1e-9)
            best, best_sim = None, 0.0
            for j, c in enumerate(clusters):
                sim = float(np.dot(c['centroid'], emb))
                if sim > best_sim:
                    best, best_sim = j, sim
            if best is None or best_sim < seuil:
                clusters.append({'centroid': emb, 'members': [emb]})
                idx = len(clusters) - 1
            else:
                idx = best
                m = clusters[idx]['members']
                m.append(emb)
                cent = np.mean(m, axis=0)
                clusters[idx]['centroid'] = cent / (np.linalg.norm(cent) + 1e-9)
            brute.append({'s': s / sr, 'e': e / sr, 'v': idx, 'emb': emb})
        # fusion des fenêtres consécutives du même locuteur
        out = []
        for seg in brute:
            if out and out[-1]['v'] == seg['v'] and seg['s'] - out[-1]['e'] < 2.0:
                out[-1]['e'] = seg['e']
                out[-1]['embs'].append(seg['emb'])
            else:
                out.append({'s': seg['s'], 'e': seg['e'], 'v': seg['v'],
                            'embs': [seg['emb']]})
        for m in out:
            mean = np.mean(m['embs'], axis=0)
            m['emb'] = [float(x) for x in (mean / (np.linalg.norm(mean) + 1e-9))]
            del m['embs']
            m['s'], m['e'] = round(m['s'], 2), round(m['e'], 2)
        return out
    except Exception as e:
        import sys
        print(f"[voix] segmenter KO: {str(e)[:80]}", file=sys.stderr)
        return []


def label_voice(event_id, voice_idx, nom, segments):
    """Consolide les empreintes des segments d'UNE voix d'un extrait dans le
    profil nommé. segments = liste de dicts contenant 'emb'."""
    data = _load()
    labels_ev = data.setdefault("labels", {}).setdefault(str(event_id), {})
    if isinstance(labels_ev, dict):
        labels_ev[f"v{voice_idx}"] = nom
    if nom == "__bruit__":
        _save(data)
        return 0
    key = _key(nom)
    prof = data["profils"].setdefault(
        key, {"nom": nom, "embeddings": [], "events": [], "maj": 0})
    prof.setdefault("nom", nom)
    prof["embeddings"].extend([seg["emb"] for seg in segments])
    if str(event_id) not in prof["events"]:
        prof["events"].append(str(event_id))
    prof["maj"] = time.time()
    if len(prof["embeddings"]) > 200:
        prof["embeddings"] = prof["embeddings"][-200:]
    _save(data)
    return len(segments)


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
