#!/usr/bin/env python3
"""Alertes caméras : brief type « Panoramic — 5008 entre dans la propriété; plaque: AG-565-FG ».

Lit les événements Frigate, les enrichit (plaque LPR, visage reconnu, description
IA vision via OpenRouter) et envoie un brief Telegram. Réglages : ~/frigate/alerts.yml.
Secrets lus dans ~/.hermes/.env (jamais affichés).
"""
import json
import os
import re
import sys
import time
import base64
import subprocess
import tempfile
import urllib.request
import websocket  # websocket-client : /ws Frigate pour les alertes temps réel
import contextlib
import threading

_NOLOCK = contextlib.nullcontext()
_EV_LOCK = threading.Lock()  # protège la dédup situations entre workers (hors state)

import yaml  # noqa: PyYAML présent sur le système

HOME = os.path.expanduser("~")
FRIGATE_API = "http://127.0.0.1:5000"
SETTINGS_PATH = os.path.join(HOME, "frigate", "alerts.yml")
STATE_PATH = os.path.join(HOME, "frigate", "alerts_state.json")
LIEUX_PATH = os.path.join(HOME, "frigate", "lieux.yml")
HERMES_ENV = os.path.join(HOME, ".hermes", ".env")

OBJ_FR = {"person": "Personne", "car": "Véhicule", "cat": "Chat", "dog": "Chien",
          "package": "Colis", "motorcycle": "Moto", "bicycle": "Vélo"}
OBJ_EMOJI = {"person": "🚶", "car": "🚗", "cat": "🐈", "dog": "🐕", "package": "📦",
             "motorcycle": "🏍️", "bicycle": "🚲"}


def load_lieux():
    try:
        with open(LIEUX_PATH) as f:
            return yaml.safe_load(f) or {}
    except Exception:
        return {}


def plan_texte(lieux, cam):
    """Texte du plan des lieux pour le prompt IA."""
    if not lieux:
        return ""
    lines = []
    addr = lieux.get("adresse")
    if addr:
        lines.append(f"Propriété : {addr}.")
    for name, desc in (lieux.get("reperes") or {}).items():
        d = " ".join(str(desc).split())
        lines.append(f"- {name.replace('_', ' ')} : {d}")
    cams = (lieux.get("cameras") or {}).get(cam) or {}
    if cams:
        lines.append(f"Vous voyez la caméra « {cams.get('nom', cam)} » "
                     f"({(' '.join(str(cams.get('position', '')).split()))}). "
                     f"Elle couvre : {' '.join(str(cams.get('couvre', '')).split())}")
    return "\n".join(lines)


def load_env_secrets():
    env = {}
    with open(HERMES_ENV) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def load_settings():
    with open(SETTINGS_PATH) as f:
        return yaml.safe_load(f)


def load_state():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except Exception:
        return {"last_ts": time.time() - 600}


def save_state(st):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATE_PATH)


def http_json(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read())


def in_quiet_hours(spec):
    if not spec:
        return False
    m = re.match(r"(\d{2}:\d{2})-(\d{2}:\d{2})$", str(spec))
    if not m:
        return False
    now = time.strftime("%H:%M")
    a, b = m.group(1), m.group(2)
    return a <= now < b if a <= b else not (b <= now < a)


def telegram_send(env, text, photo_bytes=None, video_bytes=None, silent=False):
    token = env.get("HERMES_TELEGRAM_BOT_TOKEN") or env.get("TELEGRAM_BOT_TOKEN")
    chat = env.get("TELEGRAM_HOME_CHANNEL")
    if not token or not chat:
        return None, "telegram non configuré"
    base = f"https://api.telegram.org/bot{token}"
    notify_fields = {"disable_notification": "true"} if silent else {}
    media_bytes, method, field, ctype = None, None, None, None
    if video_bytes:
        media_bytes, method, field, ctype = video_bytes, "sendVideo", "video", "video/mp4"
    elif photo_bytes:
        media_bytes, method, field, ctype = photo_bytes, "sendPhoto", "photo", "image/jpeg"
    if media_bytes:
        # Telegram limite la caption à 1024 caractères : si le brief est plus
        # long, on n'emet PAS de caption et on envoie le texte complet ensuite
        caption = text if len(text) <= 1000 else None
        boundary = "----hermesalert" + str(int(time.time()))
        body = b""
        if caption:
            body += (f"--{boundary}\r\nContent-Disposition: form-data; "
                     f"name=\"caption\"\r\n\r\n{caption}\r\n").encode()
        for name, val in dict(notify_fields, chat_id=chat).items():
            body += (f"--{boundary}\r\nContent-Disposition: form-data; "
                     f"name=\"{name}\"\r\n\r\n{val}\r\n").encode()
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
                 f"filename=\"event.{'mp4' if field == 'video' else 'jpg'}\"\r\n"
                 f"Content-Type: {ctype}\r\n\r\n").encode()
        body += media_bytes + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(
            base + "/" + method, data=body, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=15) as r:
            resp = json.loads(r.read())
        if not resp.get("ok"):
            return None, resp.get("description", "?")
        msg_id = resp["result"].get("message_id")
        # texte long : envoi complet en message(s) séparé(s) (limite 4096)
        if caption is None:
            for i in range(0, len(text), 3900):
                data = json.dumps({"chat_id": chat, "text": text[i:i + 3900]}).encode()
                req2 = urllib.request.Request(base + "/sendMessage", data=data,
                                              method="POST",
                                              headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req2, timeout=15) as r2:
                    resp2 = json.loads(r2.read())
                if not resp2.get("ok"):
                    return msg_id, resp2.get("description", "?")
        return msg_id, None
    else:
        data = dict(notify_fields, chat_id=chat, text=text)
        req = urllib.request.Request(base + "/sendMessage",
                                     data=json.dumps(data).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        resp = json.loads(r.read())
    if not resp.get("ok"):
        return None, resp.get("description", "?")
    return resp["result"].get("message_id"), None


def ai_describe(env, snapshot_bytes, detail, plate, face, cam, plan, label=None, mode="full",
                situation_ctx=None):
    if not snapshot_bytes:
        return None
    if detail == "concis":
        return None  # pas de description IA en mode concis
    max_words = 45 if detail == "detaille" else 20
    # Mémoire : les derniers événements liés (Hindsight) pour un récit continu
    ctx_mem = ""
    memories = []
    try:
        from frigate_intel import hindsight_recall
        sujet = face or plate or label or ""
        memories = hindsight_recall(f"surveillance {cam} {sujet} événement", limit=3)
        if memories:
            ctx_mem = ("\nHistorique récent (ce qui a DÉJÀ été observé et signalé, "
                       "ne pas le répéter) :\n" + "\n".join(
                f"- {m['text'][:250]}" for m in memories))
    except Exception:
        pass
    ctx = ""
    if plate:
        ctx += f" La plaque lue est {plate}."
    if face:
        ctx += f" Une personne nommée {face} est reconnue (visage)."
    continuite = (
        "\nIMPORTANT — continuité du récit : l'« Historique récent » ci-dessus résume ce qui "
        "a déjà été vu et signalé sur cette propriété. Si le sujet actuel est le même "
        "(même personne, même véhicule, même animal, même situation), tu NE RÉPÈTES PAS "
        "les descriptions déjà données (pas de nouvelle fiche d'identité complète). "
        "ACTION = une suite : commence par « La même personne... » / « Le même véhicule... » "
        "et dis uniquement l'ÉVOLUTION : ce qui a changé depuis l'historique (position, "
        "action, direction, rapprochement de la maison, objet porté, départ, arrivée). "
        "DETAILS : identifie le sujet en une courte formule de rappel, puis décris "
        "uniquement le nouveau ou le changé, plus les éléments nouveaux de la scène.\n"
        if memories else
        "\nIMPORTANT — continuité : si le sujet est manifestement déjà connu (personne "
        "régulière, véhicule habituellement présent), dis-le (« la même personne », "
        "« le véhicule habituel ») plutôt qu'une description d'identité complète.\n")
    if mode == "action":
        # ⚡ Mode rapide (~1-2 s) : l'alerte Telegram part avec cette phrase,
        # la description exhaustive est générée en tâche de fond pour Hindsight.
        task_ia = (
            "Réponds UNIQUEMENT avec la ligne ACTION suivante, sans aucune autre section :\n"
            "ACTION: une seule phrase en français, max 25 mots, style factuel et direct, "
            "sans préambule, sans titre : QUI ou QUOI (avec apparence notable : vêtements, "
            "couleurs, type, marque du véhicule), QU'IL FAIT (action en cours), et OÙ ÇA VA "
            "ou d'où ça vient si visible (portail, porte, carport, atelier, poulailler, cour). "
            "Si c'est manifestement un livreur / un visiteur / un passant, dis-le."
        )
    elif detail == "detaille":
        task_ia = (
            "Réponds EXACTEMENT en deux sections séparées, dans cet ordre, avec ces marqueurs :\n"
            "ACTION: (une seule phrase, max 25 mots, français) — QUI ou QUOI + ce qu'il fait "
            "maintenant + où il va, et l'action requise s'il y en a une (livreur à la porte, "
            "inconnu qui s'approche de la maison, véhicule inconnu qui entre...). Zéro description "
            "physique détaillée ici, zéro préambule, zéro commentaire sur la météo ou l'image.\n"
            "DETAILS: description EXHAUSTIVE en français : un paragraphe par sujet ou objet visible "
            "(chaque personne, chaque véhicule, chaque animal, chaque objet notable), sans limite de longueur. "
            "COMMENCE chaque paragraphe de sujet par « Sujet : <désignation courte> — âge estimé : <X-Y ans> ». "
            "La désignation courte est un nom plausible et réutilisable : pour une personne "
            "« Femme adulte », « Homme âgé », « Petite fille », « Adolescent », « Livreur » ; "
            "pour un véhicule la marque/modèle si identifiable (« Golf », « Utilitaire blanc »), "
            "sinon le type et la couleur (« 4x4 blanc », « Berline grise »). "
            "Estime toujours la tranche d'âge apparent en années (personne) ou l'époque/genre du véhicule. "
            "Pour CHAQUE sujet : ce qu'il est (pour une personne : sexe, âge apparent, taille, morphologie, "
            "tenue complète avec couleurs et tissus, coiffure, accessoires, ce qu'il porte dans les mains ; "
            "pour un véhicule : marque et modèle si identifiables, couleur précise, type, état, salissures, "
            "plaque si visible ; pour un animal : espèce, robe/taille) ; "
            "sa position exacte dans l'image et par rapport aux repères du plan des lieux ; "
            "son action ou état précis (mouvement, direction, posture) ; "
            "et tout détail notable (comportement suspect, angle de vue, lumière). "
            "Termine par une phrase globale sur la scène (météo, absence/présence de mouvement)."
        )
    else:
        task_ia = ("ACTION: une seule phrase en français, "
            f"max {max_words} mots, style factuel et direct, sans préambule : "
            "QUI ou QUOI (avec apparence notable : vêtements, couleurs, type, marque du véhicule), "
            "QU'IL FAIT (action en cours), et OÙ ÇA VA ou d'où ça vient si visible "
            "(portail, porte d'entrée, carport, atelier, poulailler, cour). "
            "Si c'est manifestement un livreur / un visiteur / un passant, dis-le.")
    prompt = (
        "Tu surveilles en direct une propriété privée pour son propriétaire. "
        + (f"Plan des lieux :\n{plan}\n" if plan else "")
        + ctx_mem + continuite
        + (situation_ctx or "")
        + task_ia + ctx
    )
    b64 = base64.b64encode(snapshot_bytes).decode()
    content = [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
    ]
    # Bonsai en priorité (100 % local, images privées), OpenRouter en secours
    max_bonsai = 90 if mode == "action" else 3000
    backends = [
        ("http://127.0.0.1:8080/v1/chat/completions",
         env.get("HERMES_PROVIDER_BONSAI_7DD7122A_API_KEY", ""),
         "bonsai-2.5-27b-uncensored-super", max_bonsai),
        ("https://openrouter.ai/api/v1/chat/completions",
         env.get("OPENROUTER_API_KEY", ""),
         "google/gemini-2.5-flash-lite", 300 if detail == "detaille" else 120),
    ]
    last_err = None
    for url, key, model, max_toks in backends:
        if not key:
            continue
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": max_toks,
        }
        if "127.0.0.1:8080" in url:
            # ⚡ Bonsai (llama.cpp) : thinking DÉSACTIVÉ. Le modèle dépensait
            # 300-1500 tokens de reasoning AVANT de répondre (44 s → 5 s en
            # mode full ; en mode action il épuisait les 90 tokens en pensée
            # et content restait VIDE). Gemini (OpenRouter) : ne rien ajouter.
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                resp = json.loads(r.read())
            text = resp["choices"][0]["message"].get("content") or ""
            if isinstance(text, list):  # format parts [{type: text, text: ...}]
                text = " ".join(c.get("text", "") for c in text
                                if isinstance(c, dict))
            text = text.strip()
            if text:
                return text
        except Exception as e:
            last_err = e
            print(f"[alerts] IA {model} indisponible: {str(e)[:80]}", file=sys.stderr)
    if last_err:
        return None


def annotate_snapshot(photo_bytes, ev):
    """Dessine la boîte de détection Frigate (data.box) sur le snapshot.
    Les coins de la box peuvent être inversés (x2<x1 / y2<y1) → min/max.
    Retourne les bytes annotés (ou photo_bytes inchangés si pas de box)."""
    if not photo_bytes:
        return photo_bytes
    box = (ev.get("data") or {}).get("box")
    label = ev.get("label") or "?"
    score = (ev.get("data") or {}).get("score") or 0
    if not box or len(box) != 4:
        return photo_bytes
    try:
        import io
        from PIL import Image, ImageDraw, ImageFont
        im = Image.open(io.BytesIO(photo_bytes)).convert("RGB")
        W, H = im.size
        # Format Frigate : box = [x, y, largeur, hauteur] (normalisées 0-1).
        # Confirmé par recoupement sur la boîte verte native Frigate.
        x, y, w, h = box
        left = int(x * W)
        top = int(y * H)
        right = int((x + w) * W)
        bottom = int((y + h) * H)
        left, top, right, bottom = max(0, left), max(0, top), min(W - 1, right), min(H - 1, bottom)
        if right - left < 6 or bottom - top < 6:
            return photo_bytes  # boîte trop petite pour un trait net
        d = ImageDraw.Draw(im)
        color = (255, 90, 90)
        d.rectangle([left, top, right, bottom], outline=color, width=3)
        # étiquette SOUS la boîte (demande de Cyril) ; repli au-dessus si bord bas
        txt = f"{label} {int(score * 100)}%"
        try:
            font = ImageFont.truetype(
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", max(14, H // 30))
        except Exception:
            try:
                font = ImageFont.load_default(size=14)
            except Exception:
                font = ImageFont.load_default()
        try:
            b = d.textbbox((0, 0), txt, font=font)
            tw, th = b[2] - b[0], b[3] - b[1]
        except AttributeError:
            tw, th = d.textsize(txt, font=font)
        ly = bottom + 4
        if ly + th + 4 > H - 1:
            ly = max(2, top - th - 5)
        d.rectangle([left, ly, left + tw + 4, ly + th + 4], fill=color)
        d.text((left + 2, ly + 1), txt, fill=(255, 255, 255), font=font)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=92)
        return buf.getvalue()
    except Exception as e:
        print(f"[alerts] annotation box: {str(e)[:60]}", file=sys.stderr)
        return photo_bytes


def fetch_snapshot(cam, event_id, ev=None):
    # Frigate 0.18 : snapshot d'événement = /api/events/{id}/snapshot.jpg
    # (l'ancienne URL /api/{cam}/{id}/snapshot.jpg matche /{camera}/{label}/
    #  et renvoie un placeholder noir)
    url = f"{FRIGATE_API}/api/events/{event_id}/snapshot.jpg"
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            data = r.read()
        # garde-fou : image quasi noire = placeholder
        if len(data) == 15027:  # taille exacte du placeholder noir observée
            return None
        return annotate_snapshot(data, ev) if ev is not None else data
    except Exception:
        return None


def _mp4_codec(data):
    """Codec vidéo d'un mp4 en mémoire (probe rapide, None si illisible)."""
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(data)
        tmp = f.name
    try:
        p = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", tmp],
            capture_output=True, text=True, timeout=15)
        codec = (p.stdout or "").strip().splitlines()[0].strip() if p.stdout.strip() else None
        return codec
    except Exception:
        return None
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def transcode_for_telegram(data, max_height=1080):
    """H.265/4K → H.264 yuv420p faststart : c'est ce que Telegram sait lire.
    Les flux mains Reolink sont tous en HEVC (même les URLs « h264 ») et
    Telegram casse la lecture des clips HEVC — on transcode systématiquement
    si le codec ne va pas."""
    try:
        codec = _mp4_codec(data)
    except Exception:
        codec = None
    if codec in ("h264", "mpeg4", None):
        return data
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(data)
        src = f.name
    dst = src + ".h264.mp4"
    try:
        p = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-fflags", "+genpts+discardcorrupt", "-i", src,
             "-vf", f"scale=-2:'min({max_height},ih)'",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
             "-movflags", "+faststart", dst],
            capture_output=True, text=True, timeout=90)
        if p.returncode == 0 and os.path.getsize(dst) > 2000:
            out = open(dst, "rb").read()
            print(f"[alerts] clip transcodé {codec}→h264: {len(data)//1024} Ko → {len(out)//1024} Ko")
            return out
        print(f"[alerts] transcodage KO ({p.stderr.strip()[:120]}), envoi du clip brut", file=sys.stderr)
        return data
    except Exception as e:
        print(f"[alerts] transcodage exception: {e}, envoi du clip brut", file=sys.stderr)
        return data
    finally:
        for path in (src, dst):
            try:
                os.unlink(path)
            except OSError:
                pass


def transcribe_speech(event_id, timeout=90):
    """Transcrit l'audio d'un event speech via whisper large-v3 dans le conteneur
    Frigate. Retourne le texte ou None (lent ~30-60 s mais les events speech
    sont rares ; le GPU est saturé par Bonsai → CPU int8)."""
    url = f"{FRIGATE_API}/api/events/{event_id}/clip.mp4"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            data = r.read()
        if not (len(data) > 2000 and data[4:8] == b"ftyp"):
            return None
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
            f.write(data)
            src = f.name
        # cache partagé avec l'interface d'étiquetage + l'identification
        cache_dir = "/home/cyril/frigate/media/voix"
        os.makedirs(cache_dir, exist_ok=True)
        wav = os.path.join(cache_dir, event_id.replace('/', '_') + ".wav")
        p = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src,
                            "-map", "0:a:0", "-ar", "16000", "-ac", "1", wav],
                           capture_output=True, text=True, timeout=60)
        os.unlink(src)
        if p.returncode != 0 or not os.path.exists(wav) or os.path.getsize(wav) < 2000:
            return None
        # ⚡ Voie rapide : daemon résident (modèle déjà chargé) → ~2-5 s au lieu
        # de 30-60 s (chargement faster-whisper à chaque docker exec).
        try:
            req = urllib.request.Request(
                "http://127.0.0.1:8124/transcribe",
                data=json.dumps({"wav": wav, "language": "fr"}).encode(),
                headers={"Content-Type": "application/json"})
            rep = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
            os.unlink(wav)
            txt = rep.get("text", "").strip()
            return txt or None
        except Exception:
            pass  # daemon absent → fallback docker exec (lent mais fonctionnel)
        code = ("import sys, io\n"
                "from faster_whisper import WhisperModel\n"
                "m = WhisperModel('large-v3', device='cpu', compute_type='int8', "
                "download_root='/config/model_cache')\n"
                "data = sys.stdin.buffer.read()\n"
                "import tempfile, os\n"
                "tf = tempfile.NamedTemporaryFile(suffix='.wav', delete=False)\n"
                "tf.write(data); tf.close()\n"
                "segs, info = m.transcribe(tf.name, language='fr', beam_size=1, "
                "vad_filter=True)\n"
                "print(' '.join(s.text for s in segs).strip())\n"
                "os.unlink(tf.name)\n")
        with open(wav, "rb") as f:
            p2 = subprocess.run(["docker", "exec", "-i", "frigate", "python3", "-c", code],
                                stdin=f, capture_output=True, text=True, timeout=timeout)
        os.unlink(wav)
        txt = (p2.stdout or "").strip()
        return txt if (p2.returncode == 0 and txt) else None
    except Exception as e:
        print(f"[alerts] transcription speech KO: {str(e)[:80]}", file=sys.stderr)
        return None


def fetch_clip(cam, event_id):
    """Clip vidéo de l'événement (nécessite le record), prêt pour Telegram."""
    # 0.18 : la route est /api/events/{id}/clip.mp4 ; /api/{cam}/{ts1}/{ts2}/clip.mp4
    # est une autre route (plage horaire) qui renvoie "Event not found"
    url = f"{FRIGATE_API}/api/events/{event_id}/clip.mp4"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            data = r.read()
        # un clip mp4 valide commence par 4 octets de taille puis 'ftyp'
        if not (len(data) > 2000 and data[4:8] == b"ftyp"):
            return None
        return transcode_for_telegram(data)
    except Exception:
        return None


def wait_plate_or_face(cam, event_id, want_plate, want_face, tries=4):
    """LPR/face arrivent quelques secondes après l'événement — on attend un peu.
    Perf : 4 essais × 1,2 s (≈ 5 s max) au lieu de 6 × 2,5 s (15 s) — la
    sub_label arrive dans les 3 s dans le cas favorable, au-delà on perdait
    du temps sur CHAQUE person/car sans plaque/visage."""
    ev = None
    for _ in range(tries):
        try:
            ev = http_json(f"{FRIGATE_API}/api/events/{event_id}")
        except Exception:
            ev = ev or {}
        data = ev.get("data") or {}
        sl = ev.get("sub_label") or data.get("sub_label")
        subs = sl if isinstance(sl, list) else ([sl] if isinstance(sl, str) else [])
        # LPR 0.18 : la plaque inconnue arrive dans recognized_license_plate
        rlp = data.get("recognized_license_plate")
        if isinstance(rlp, list):
            subs += [x for x in rlp if isinstance(x, str)]
        elif isinstance(rlp, str) and rlp.strip():
            subs.append(rlp)
        plate_seen = any(re.match(r"^[A-Z0-9]{2}[- ]?\d{3}[ -]?[A-Z0-9]{2}$", str(s))
                         for s in subs)
        face_seen = any(isinstance(s, str) and not plate_seen for s in subs) and label_is_person(data)
        if (not want_plate or plate_seen) and (not want_face or face_seen):
            break
        time.sleep(1.2)
    return ev or {}


def label_is_person(data):
    return (data.get("label") == "person") if isinstance(data, dict) else False


# ── Piste d'audit : chaque event Frigate doit avoir une trace de son sort ──
AUDIT_PATH = os.path.join(HOME, "frigate", "audit_trail.jsonl")
UNSENT_PATH = os.path.join(HOME, "frigate", "unsent.jsonl")


def audit_trail(ev, action):
    """Trace {id, action} pour l'auditeur indépendant (frigate-watchdog.timer)."""
    try:
        with open(AUDIT_PATH, "a") as f:
            f.write(json.dumps({
                "id": ev.get("id"), "cam": ev.get("camera"),
                "label": ev.get("label"),
                "score": round((ev.get("data") or {}).get("score", 0), 2),
                "action": action, "t": time.time(),
                "start": ev.get("start_time")}) + "\n")
    except Exception as e:
        # jamais silencieux : la piste d'audit est critique
        print(f"[alerts] audit_trail KO: {e}", file=sys.stderr)


def queue_unsent(env, text, photo_bytes=None):
    """File persistante des envois Telegram échoués — rejetée à chaque tick."""
    try:
        p = None
        if photo_bytes:
            p = os.path.join(HOME, "frigate", "preuves", "unsent")
            os.makedirs(p, exist_ok=True)
            p = os.path.join(p, f"{int(time.time())}.jpg")
            with open(p, "wb") as f:
                f.write(photo_bytes)
        with open(UNSENT_PATH, "a") as f:
            f.write(json.dumps({"text": text, "photo": p, "t": time.time()}) + "\n")
    except Exception:
        pass


def flush_unsent(env, max_n=10):
    """Retente les envois échoués ; garde ceux qui échouent encore."""
    if not os.path.exists(UNSENT_PATH):
        return
    lignes = [l for l in open(UNSENT_PATH) if l.strip()]
    if not lignes:
        return
    restant, envoyes = [], 0
    for l in lignes:
        if envoyes >= max_n:          # quota atteint : on garde le reste tel quel
            restant.append(l)
            continue
        try:
            e = json.loads(l)
        except Exception:
            continue                  # ligne corrompue : jetée
        photo = None
        if e.get("photo") and os.path.exists(e["photo"]):
            try:
                photo = open(e["photo"], "rb").read()
            except Exception:
                photo = None
        _, err = telegram_send(env, "⏳ (retard) " + e["text"], photo)
        if err:
            restant.append(l)
        else:
            envoyes += 1
            if e.get("photo"):
                try:
                    os.remove(e["photo"])
                except Exception:
                    pass
    with open(UNSENT_PATH, "w") as f:
        f.writelines(restant)



def build_brief(ev, settings, env, lieux, prefix="", state=None):
    cam = ev["camera"]
    cams = (lieux.get("cameras") or {}).get(cam) or {}
    nom = cams.get("nom") or OBJ_FR.get(cam, cam)
    label = ev.get("label", "?")
    emoji = OBJ_EMOJI.get(label, "📹")
    quoi = OBJ_FR.get(label, label)
    score = ev.get("data", {}).get("score", 0)
    # ── Plaque LPR : jamais d'alerte brute « license_plate (90 %) » ──
    # Une lecture au format plaque française → notification « 🔖 Plaque lue ».
    # Tout le reste (OSD horodaté, herbe, bruit IR) → ignoré en silence.
    if label == "license_plate":
        rp = str((ev.get("data") or {}).get("recognized_license_plate") or "").strip()
        valide = (re.match(r"^[A-Z]{2}-\d{3}-[A-Z]{2}$", rp)
                  or re.match(r"^\d{3}\s?[A-Z]{3}\s?\d{2,3}$", rp))
        if not valide:
            audit_trail(ev, "ignore_lpr")
            return None
        state = state or {}
        vues = state.setdefault("plates_recentes", {})
        if time.time() - vues.get(rp, 0) < 900:   # même plaque → silence 15 min
            return None
        vues[rp] = time.time()
        brief = f"🔖 Plaque {rp} lue ({nom}, {int(score*100)} %)"
        fiche = (f"LPR {nom} : plaque {rp} reconnue à {int(score*100)} % le "
                 f"{time.strftime('%d/%m/%Y à %Hh%M', time.localtime(ev.get('start_time', time.time())))}.")
        return brief, None, fiche, {"plate": rp, "cam": cam, "label": label,
                                    "score": score, "start_time": ev.get("start_time")}
    # Seuil nocturne abaissé : une personne à 0,52 la nuit ne doit pas disparaître
    seuil = settings.get("score_min", 0.65)
    if in_quiet_hours(str(settings.get("nuit_bas", "21:30-07:30"))):
        seuil = min(seuil, settings.get("score_min_nuit", 0.50))
    if score < seuil:
        # ⚡ FIX « événements ratés » : person/car ne sont JAMAIS silencieux.
        # Sous le seuil → alerte légère immédiate (une ligne, sans photo/IA).
        # Le digest silencieux reste pour les labels mineurs (cat, dog...).
        if label in ("person", "car"):
            qui = OBJ_FR.get(label, label)
            t0 = ev.get("start_time", time.time())
            brief = (f"⚡ {emoji} {nom} — {qui} détecté ({int(score*100)} %) "
                     f"à {time.strftime('%H:%M', time.localtime(t0))}")
            fiche = (f"Surveillance {nom} le {time.strftime('%d/%m/%Y à %Hh%M', time.localtime(t0))} "
                     f"— {qui} sous le seuil ({int(score*100)} % < {int(seuil*100)} %), "
                     f"alerte légère envoyée sans analyse IA.")
            meta = {"legere": True, "score": score, "label": label, "cam": cam,
                    "start_time": t0, "face": None, "plate": None, "nouveaute": None}
            return brief, None, fiche, meta
        # Traçabilité + digest : les sous-seuil mineurs sont regroupés (⚡ silencieux)
        # au lieu de disparaître — plus une fiche 📉 dans Hindsight.
        audit_trail(ev, "digest_mineur")
        try:
            hindsight_store(
                env, f"📉 {OBJ_FR.get(label, label)} détecté sous le seuil "
                f"({int(score*100)} % < {int(seuil*100)} %) — regroupé au digest.",
                cam, label, score)
        except Exception:
            pass
        if state is not None:
            state.setdefault("pending", {}).setdefault(cam, []).append(
                {"label": label, "score": round(score, 2),
                 "h": time.strftime("%H:%M", time.localtime(ev.get("start_time", time.time()))),
                 "t": time.time()})
        print(f"[alerts] skip score {label} {int(score*100)}% < {int(seuil*100)}% ({cam}) → digest",
              file=sys.stderr)
        return None

    # ── Events AUDIO (speech) : le déclencheur est le micro, pas le détecteur
    # visuel. Demander une description d'image invite l'IA à inventer (ex.
    # « petit chien blanc » sur une pelouse vide du 09/12) → alerte sonore :
    # texte factuel + photo de contexte, JAMAIS de description IA de l'image.
    if label == "speech":
        t0 = ev.get("start_time", time.time())
        photo_son = fetch_snapshot(cam, ev["id"], ev) if settings.get("photo", True) else None
        # Transcription whisper : le contenu réel de ce qui a été dit
        transcript = transcribe_speech(ev["id"])
        # Identification du locuteur par empreinte vocale (profils consolides
        # via l'interface http://192.168.0.190:8890)
        qui = None
        sim_txt = ""
        try:
            import voix_intel
            wp = (os.path.join("/home/cyril/frigate/media/voix",
                               ev["id"].replace('/', '_') + ".wav"))
            if os.path.exists(wp) and os.path.getsize(wp) > 2000:
                qui, sim = voix_intel.identify(wp)
                sim_txt = f" ({int(sim*100)} %)" if qui else ""
        except Exception as e:
            print(f"[alerts] identification voix KO: {str(e)[:60]}", file=sys.stderr)
        qui_txt = f"Voix de {qui}{sim_txt}" if qui else "Voix/parole détectée"
        if transcript:
            t_short = transcript if len(transcript) <= 180 else transcript[:177] + "…"
            brief = (f"🔊 {nom} — {qui_txt} ({int(score*100)} %) "
                     f"à {time.strftime('%H:%M', time.localtime(t0))} :\n"
                     f"« {t_short} »")
            fiche = (f"Audio {nom} le {time.strftime('%d/%m/%Y à %Hh%M', time.localtime(t0))} — "
                     f"parole détectée à {int(score*100)} % (event speech), locuteur : {qui or 'inconnu'}. "
                     f"Transcription whisper : « {transcript} ». Photo jointe à titre de contexte ; "
                     f"aucune description visuelle produite car aucune détection d'objet ne "
                     f"corrobore l'image.")
        else:
            brief = (f"🔊 {nom} — {qui_txt} ({int(score*100)} %) "
                     f"à {time.strftime('%H:%M', time.localtime(t0))}")
            fiche = (f"Audio {nom} le {time.strftime('%d/%m/%Y à %Hh%M', time.localtime(t0))} — "
                     f"parole détectée à {int(score*100)} % (event speech), locuteur : {qui or 'inconnu'}. "
                     f"Pas de transcription disponible. Photo jointe à titre de contexte ; aucune "
                     f"description visuelle produite car aucune détection d'objet ne corrobore "
                     f"l'image.")
        meta = {"audio": True, "score": score, "label": label, "cam": cam,
                "start_time": t0, "face": None, "plate": None, "nouveaute": None}
        return brief, photo_son, fiche, meta

    detail = settings.get("detail", "normal")

    face, plate = None, None
    if settings.get("visage", True) or settings.get("plaque", True):
        ev = wait_plate_or_face(
            cam, ev["id"],
            settings.get("plaque", True) and label == "car",
            settings.get("visage", True) and label == "person")
        sl = ev.get("sub_label")
        subs = sl if isinstance(sl, list) else ([sl] if isinstance(sl, str) else [])
        for s in subs:
            if re.match(r"^[A-Z0-9]{2}[- ]?\d{3}[ -]?[A-Z0-9]{2}$", str(s)):
                plate = s
            elif label == "person":
                face = s
    if label == "car" and settings.get("plaque", True) and not plate:
        data = ev.get("data", {})
        rp = (data.get("recognized_license_plate") or data.get("recognized_plate")
              or data.get("plates") or [])
        if isinstance(rp, str) and rp.strip():
            rp = [rp]
        if isinstance(rp, list) and rp:
            plate = (rp[0].get("label") if isinstance(rp[0], dict) else str(rp[0]))

    # ── Situations : une personne/véhicule qui passe de cam en cam = UN message ──
    now = ev.get("start_time", time.time())
    if face:
        cle, fenetre = f"face:{face}", 300          # même visage → 5 min
    elif plate:
        cle, fenetre = f"plate:{plate}", 900        # même plaque → 15 min
    else:
        cle = f"label:{label}"
        fenetre = {"person": 300, "car": 900, "cat": 300, "dog": 300}.get(label, 180)
    with _EV_LOCK:  # dédup situations thread-safe (Lock module, JAMAIS dans state)
        situations = (state or {}).setdefault("situations", {})
        for k in [k for k, s in situations.items() if now - s["t_last"] > 1800]:
            del situations[k]
        prec = situations.get(cle)
        ras_flag = prec.get("ras") if prec else None       # dict AVANT conversion tuple
        ras_t = prec.get("ras_t", 0) if prec else 0
        prec = (prec["n"], prec["t_last"], list(prec["cams"]), prec.get("debut")) \
            if prec else None
        continuation = prec and now - prec[1] <= fenetre
        if continuation:
            n, t_last, cams_list, premiere = prec
            situations[cle]["n"] = n + 1
            situations[cle]["t_last"] = now
            if cam not in situations[cle]["cams"]:
                situations[cle]["cams"].append(cam)
            n, cams_vue = n + 1, situations[cle]["cams"]
            heure_c = time.strftime('%d/%m/%Y à %Hh%M', time.localtime(now))
            # 🔇 RAS confirmé il y a < 30 min : sujet immobile, déjà vérifié par
            # l'IA → SILENCE TOTAL (pas d'IA, pas de notification, pas de fiche ;
            # l'audit trail suffit pour le watchdog). Coût : zéro.
            if ras_flag and now - ras_t < 1800:
                situations[cle]["ras_t"] = now
                audit_trail(ev, "suite_ras")
                return None
            # Vérification IA : y a-t-il une ÉVOLUTION depuis la description
            # précédente ? (photo + description complète — thinking off, ~6 s)
            photo = fetch_snapshot(cam, ev["id"], ev) if settings.get("photo", True) else None
            desc = None
            if settings.get("description_ia", True) and photo:
                sit_ctx = (f"\nCONTEXTE DE SUITE : ce sujet a déjà été signalé à {premiere} "
                           f"(caméras : {', '.join(cams_list)}). Réponds EXACTEMENT avec ces "
                           f"trois lignes, dans cet ordre :\n"
                           f"CHANGEMENT: OUI ou NON (a-t-il BOUGÉ ou AGI depuis la dernière "
                           f"observation — départ, arrivée, déplacement, changement de posture ? "
                           f"Un sujet immobile qui reste à la même place = NON)\n"
                           f"ACTION: une phrase max 25 mots décrivant ce qu'il fait MAINTENANT "
                           f"(si CHANGEMENT: NON, écris RAS)\n"
                           f"DETAILS: ce qui a changé (si NON, écris RAS)")
                desc = ai_describe(env, photo, detail, plate, face, cam,
                                   plan_texte(lieux, cam), label=label, mode="full",
                                   situation_ctx=sit_ctx)
            act, det, changement = None, None, None
            if desc:
                m_chg = re.search(r"CHANGEMENT\s*:\s*(OUI|NON)", desc, re.I)
                m_act = re.search(r"ACTION\s*:\s*(.+?)(?=\n\s*DETAILS\s*:|\Z)",
                                  desc, re.M | re.I | re.S)
                m_det = re.search(r"DETAILS\s*:\s*([\s\S]+)\Z", desc, re.M | re.I)
                if m_chg:
                    changement = m_chg.group(1).upper()
                if m_act:
                    act = " ".join(m_act.group(1).split())
                if m_det:
                    det = m_det.group(1).strip()
            # verrou structuré : CHANGEMENT: NON ou réponse RAS → silence
            if (changement == "NON" or not act
                    or act.strip().upper().startswith("RAS")):
                # Aucune évolution → silence : pas de notification, pas de fiche
                situations[cle]["ras"] = True
                situations[cle]["ras_t"] = now
                audit_trail(ev, "suite_ras")
                return None
            # ⚡ Une ÉVOLUTION existe → brief COMPLET (ACTION + DESCRIPTION DÉTAILLÉE)
            situations[cle]["ras"] = False
            fiche = (f"Surveillance {nom} le {heure_c} — suite de situation {cle} "
                     f"(vue n°{n}, caméras {', '.join(cams_vue)}). Première "
                     f"description à {premiere}. Objet {quoi} à {int(score*100)} %.")
            if face:
                fiche += f" Visage reconnu : {face}."
            if plate:
                fiche += f" Plaque lue : {plate}."
            fiche += f"\n{det or act}"
            body = act[0].upper() + act[1:]
            if face:
                body += f" — Visage reconnu : {face}"
            if plate:
                body += f" ; plaque : {plate}"
            brief = f"{emoji} {nom} — {body}"
            if det:
                brief += f"\n{det}"
            meta = {"nouveaute": None, "face": face, "plate": plate, "cam": cam,
                    "label": label, "score": score, "start_time": now, "cle": cle}
            return brief, photo, fiche, meta
        situations[cle] = {"n": 1, "t_last": now, "cams": [cam],
                           "debut": time.strftime("%Hh%M", time.localtime(now))}

    photo = fetch_snapshot(cam, ev["id"], ev) if settings.get("photo", True) else None
    # ⚡ UNE SEULE génération IA (thinking off → ~6 s) : la description complète
    # alimente le brief Telegram COMPLET (ACTION + DETAILS) ET la fiche fond.
    desc, details = None, None
    if settings.get("description_ia", True) and photo:
        desc = ai_describe(env, photo, detail, plate, face, cam,
                           plan_texte(lieux, cam), label=label, mode="full")

    # Détection de nouveauté : véhicule jamais vu → 🆕 (l'apprentissage complet
    # se fera en tâche de fond avec la description détaillée)
    nouveaute = None
    if desc and label == "car":
        try:
            from frigate_intel import classify_known
            est_nouveau, info = classify_known(desc, "vehicules")
            if est_nouveau is True:
                nouveaute = info
        except Exception as e:
            print(f"[alerts] nouveauté KO: {str(e)[:60]}", file=sys.stderr)

    # Historique du sujet : « déjà vu le ... » depuis Hindsight
    historique = None
    try:
        from frigate_intel import hindsight_recall
        if plate:
            q_hist = f"surveillance plaque {plate} véhicule"
        elif face:
            q_hist = f"surveillance présence visage {face}"
        else:
            q_hist = f"surveillance {OBJ_FR.get(label, label)} {nom} {(desc or '')[:100]}"
        occ = []
        for m in (hindsight_recall(q_hist, limit=6) or []):
            t = m.get("text", "") if isinstance(m, dict) else str(m)
            nom_m = (re.search(r"caméra «\s*([^»]+?)\s*»", t)
                     or re.search(r"Surveillance ([\wéèàê -]{2,25}?) le ", t))
            for d, hh, mm in re.findall(r"le (\d{2}/\d{2}/\d{4}) à (\d{1,2})\s*h\s*(\d{2})", t):
                h = f"{int(hh):02d}h{mm}"
                if (d, h) != (time.strftime("%d/%m/%Y", time.localtime(now)),
                              time.strftime("%Hh%M", time.localtime(now))):
                    occ.append((d, h, nom_m.group(1).strip() if nom_m else "?"))
        if occ:
            occ = sorted(set(occ), key=lambda x: (x[0][6:], x[0][3:5], x[0][:2]))[-3:]
            historique = "📚 Déjà vu : " + ", ".join(
                f"{d} à {h} ({n})" for d, h, n in occ)
    except Exception as e:
        print(f"[alerts] historique KO: {str(e)[:60]}", file=sys.stderr)

    # Brief : extraire ACTION et DETAILS de la description complète
    action = desc
    if desc and re.search(r"^\s*ACTION\s*:", desc, re.M | re.I):
        m_act = re.search(r"ACTION\s*:\s*(.+?)(?=\n\s*DETAILS\s*:|\Z)",
                          desc, re.M | re.I | re.S)
        m_det = re.search(r"DETAILS\s*:\s*([\s\S]+)\Z", desc, re.M | re.I)
        if m_act:
            action = " ".join(m_act.group(1).split())
        if m_det:
            details = m_det.group(1).strip()
    if action and not re.search(r"^\s*ACTION\s*:", desc or "", re.M | re.I):
        # pas de marqueurs ACTION/DETAILS → l'IA a répondu en prose : la 1re
        # phrase sert d'action, tout le reste en details
        parts = action.split("\n", 1)
        action = " ".join(parts[0].split())
        details = details or (parts[1].strip() if len(parts) > 1 else None)
    if action:
        body = action[0].upper() + action[1:]
    else:
        body = f"{quoi} ({int(score*100)} %)"
    if nouveaute:
        body = "🆕 Véhicule jamais vu — " + body
    if face:
        body += f" — Visage reconnu : {face}"
    if plate:
        body += f" ; plaque : {plate}"
    brief = f"{emoji} {nom} — {body}"
    if details:
        brief += f"\n{details}"  # brief COMPLET : description détaillée dans le message
    # 🔎 Caractérisation fine CLIP (crop bbox, ~0,3-0,9 s) : attributs objectifs
    ligne_caract = None
    try:
        _spec_c = __import__("importlib.util", fromlist=["util"]).spec_from_file_location(
            "frigate_caract", f"{HOME}/frigate/frigate_caract.py")
        _fc = __import__("importlib.util", fromlist=["util"]).module_from_spec(_spec_c)
        _spec_c.loader.exec_module(_fc)
        _box = (ev.get("data") or {}).get("box")
        _att = (_fc.Caract.instance().voiture(photo, ev["id"], _box)
                if label == "car" else
                _fc.Caract.instance().personne(photo, ev["id"], _box))
        if _att:
            ligne_caract = _fc.ligne_brief(_att, label)
            brief += f"\n{ligne_caract}"
    except Exception as e:
        print(f"[alerts] caractérisation KO: {str(e)[:60]}", file=sys.stderr)
    if historique:
        brief += f"\n{historique}"
    # Profil statistique : en tâche de fond avec la description détaillée
    # (la ligne de profil ira dans la fiche Hindsight complète)
    if prefix:
        brief = prefix + brief
    # Fiche Hindsight : en-tête structuré + description exhaustive par sujet/objet
    heure = time.strftime("%d/%m/%Y à %Hh%M", time.localtime(ev.get("start_time", time.time())))
    fiche = (
        f"Surveillance {nom} le {heure} — objet détecté : {quoi}, "
        f"confiance {int(score*100)} %, caméra {cam}."
    )
    if plate:
        fiche += f" Plaque lue : {plate}."
    if face:
        fiche += f" Visage reconnu : {face}."
    if historique:
        fiche += f" {historique}."
    if nouveaute:
        fiche += " Véhicule JAMAIS VU sur la propriété (première apparition)."
    fiche += f"\n{details or action}" if (details or action) else "\nPas de description IA disponible."
    # ⚡ Tâche de fond : apprentissage + profil visuel + fiche complète
    # (la description IA est déjà là — plus d'appel Bonsai redondant ici)
    if desc:
        _bg = threading.Thread(
            target=_enrichissement_fond, daemon=True, args=(
                env, desc, label, cam, plate, face, ev.get("id"), fiche, score))
        _bg.start()

    # Présence famille : visage reconnu → mémoire + journal de présence (silencieux)
    if face:
        try:
            heure_p = time.strftime("%d/%m/%Y à %Hh%M",
                                    time.localtime(ev.get("start_time", time.time())))
            env2 = env
            hindsight_store(env2, f"Présence reconnue : {face} à {nom} le {heure_p} "
                            f"(caméra {cam}).", cam, "presence", score)
            pj = os.path.join(HOME, "frigate", "presence.json")
            try:
                pres = json.load(open(pj))
            except Exception:
                pres = []
            pres.append({"who": face, "when": ev.get("start_time", time.time()),
                         "cam": cam, "nom": nom})
            json.dump(pres[-500:], open(pj, "w"))
        except Exception as e:
            print(f"[alerts] présence KO: {str(e)[:60]}", file=sys.stderr)

    meta = {"nouveaute": nouveaute, "face": face, "plate": plate, "cam": cam,
            "label": label, "score": score, "start_time": ev.get("start_time", 0)}
    return brief, photo, fiche, meta


def _enrichissement_fond(env, desc_full, label, cam, plate, face,
                         ev_id, fiche_sync, score):
    """⚡ Tâche de fond : apprentissage du véhicule + profil visuel + fiche
    complète dans Hindsight. La description IA est déjà générée
    synchronement pour le brief — AUCUN appel Bonsai ici (zéro délai)."""
    try:
        if desc_full and label == "car":
            try:
                from frigate_intel import classify_known, learn_object
                est, info = classify_known(desc_full, "vehicules")
                if est is True:
                    learn_object(info, "vehicules")
            except Exception as e:
                print(f"[alerts] apprentissage KO: {str(e)[:60]}", file=sys.stderr)
        fiche = fiche_sync
        try:
            import importlib.util as _ilu
            _spec = _ilu.spec_from_file_location(
                "frigate_profils", f"{HOME}/frigate/frigate_profils.py")
            _fp = _ilu.module_from_spec(_spec)
            _spec.loader.exec_module(_fp)
            ligne_profil, _ = _fp.maj(ev_id, label, cam, desc_full or "", plate, face,
                                      api_key=env.get("FRIGATE_API_KEY"))
            if ligne_profil:
                fiche += f" {ligne_profil}."
        except Exception as e:
            print(f"[alerts] profils (fond) KO: {str(e)[:60]}", file=sys.stderr)
        # fusion des attributs CLIP dans le profil (vote multi-vues)
        try:
            _spec_c = __import__("importlib.util", fromlist=["util"]).spec_from_file_location(
                "frigate_caract", f"{HOME}/frigate/frigate_caract.py")
            _fc = __import__("importlib.util", fromlist=["util"]).module_from_spec(_spec_c)
            _spec_c.loader.exec_module(_fc)
            _att = (_fc.Caract.instance()._cache.get(ev_id, {}) or {}).get(
                "vehicule" if label == "car" else "personne")
            if _att:
                attrs = {k: v for k, v in _att.items()
                         if not k.startswith("conf_") and v and k not in ("accessoires",)}
                if label == "person" and _att.get("accessoires"):
                    attrs["accessoires"] = ", ".join(a for a, _ in _att["accessoires"])
                spec_p = __import__("importlib.util", fromlist=["util"]).spec_from_file_location(
                    "frigate_profils", f"{HOME}/frigate/frigate_profils.py")
                fp = __import__("importlib.util", fromlist=["util"]).module_from_spec(spec_p)
                spec_p.loader.exec_module(fp)
                cons = fp.enrich(ev_id, attrs)
                if cons:
                    fiche += " Caractéristiques profil : " + ", ".join(
                        f"{k}={v}" for k, v in cons.items() if v)
        except Exception as e:
            print(f"[alerts] enrich profil KO: {str(e)[:60]}", file=sys.stderr)
        hindsight_store(env, fiche, cam, label, score)
    except Exception as e:
        print(f"[alerts] enrichissement fond KO: {str(e)[:80]}", file=sys.stderr)


def hindsight_store(env, brief, cam, label, score):
    url = env.get("HINDSIGHT_API_URL", "").strip()
    key = env.get("HINDSIGHT_API_KEY", "").strip()
    if not url or not key:
        return None
    body = {
        "items": [{
            "content": brief.replace("\n", " "),
            "context": "surveillance caméras",
            "tags": ["surveillance", cam, label, time.strftime("%Y-%m-%d")],
        }],
        "async": True,
    }
    req = urllib.request.Request(
        f"{url}/v1/default/banks/Hermes/memories", data=json.dumps(body).encode(),
        method="POST", headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read()).get("operation_id")
    except Exception as e:
        print(f"[alerts] hindsight indisponible: {str(e)[:80]}", file=sys.stderr)
        return None


def process_once():
    settings = load_settings()
    env = load_env_secrets()
    state = load_state()
    flush_unsent(env)   # re-tente les envois Telegram échoués précédemment
    cams = settings.get("cameras", "all")
    cam_q = "" if cams in (None, "all", ["all"]) else "&camera=" + ",".join(cams)
    events = http_json(f"{FRIGATE_API}/api/events?after={state['last_ts']}{cam_q}&limit=50")
    events.sort(key=lambda e: e.get("start_time", 0))
    last_sent = state.get("last_sent", {})
    # Flush des digests anciens : un événement en attente > 15 min sort même seul
    from collections import Counter
    from frigate_alerts_helpers import cam_names
    now_tick = time.time()
    _noms = cam_names()
    pnd = state.setdefault("pending", {})
    for _cam in [c for c, ps in pnd.items()
                 if ps and now_tick - ps[0].get("t", 0) > 900]:
        _old = pnd.pop(_cam, [])
        _counts = Counter(p["label"] for p in _old)
        _detail = ", ".join(f"{v}× {OBJ_FR.get(k, k)}" for k, v in _counts.items())
        _lignes = "\n".join(f"  {p['h']} — {p['label']} ({int(p['score']*100)} %)"
                            for p in _old[-8:])
        dig = (f"⚡ Digest {_noms.get(_cam, _cam)} — {_old[0]['h']}→"
               f"{_old[-1]['h']} : {len(_old)} événements en pause ({_detail}) :\n"
               f"{_lignes}")
        _m3, _e3 = telegram_send(env, dig, silent=True)
        if not _e3:
            last_sent[_cam] = now_tick
    def _traiter(ev):
        ts = ev.get("start_time", 0)
        if ev.get("has_snapshot") is False and ev.get("label") != "speech":
            # Pas de snapshot (redémarrage Frigate, échec capture) : on ne perd
            # PAS les person/car — alerte légère sans photo, comme sous-seuil.
            if ev.get("label") in ("person", "car"):
                t0 = ts
                nom2 = (load_lieux().get("cameras", {}).get(ev["camera"], {}) or {}).get(
                    "nom") or OBJ_FR.get(ev["camera"], ev["camera"])
                lab2 = ev.get("label")
                brief = (f"⚡ {OBJ_EMOJI.get(lab2, '📹')} {nom2} — "
                         f"{OBJ_FR.get(lab2, lab2)} détecté "
                         f"({int((ev.get('data') or {}).get('score', 0)*100)} %, sans photo) "
                         f"à {time.strftime('%H:%M', time.localtime(t0))}")
                fiche = (f"Surveillance {nom2} le {time.strftime('%d/%m/%Y à %Hh%M', time.localtime(t0))} "
                         f"— {OBJ_FR.get(lab2, lab2)} détecté sans snapshot disponible, "
                         f"alerte légère envoyée.")
                msg_id, err = telegram_send(env, brief, silent=True)
                if err:
                    audit_trail(ev, "echec_envoi")
                    queue_unsent(env, brief)
                else:
                    audit_trail(ev, "alerte_legere_sans_snapshot")
                    hindsight_store(env, fiche, ev["camera"], lab2,
                                    (ev.get("data") or {}).get("score", 0))
                    last_sent[ev["camera"]] = time.time()
                    print(f"[alerts] envoyé (sans photo): {brief[:90]}")
                return
            audit_trail(ev, "ignore_sans_snapshot")
            return
        label = ev.get("label")
        objets = settings.get("objets") or []
        if label not in objets and objets not in ("all", ["all"], None):
            audit_trail(ev, "ignore_label")
            return
        cam = ev["camera"]
        # 🔊 Conversations : TOUJOURS notifiées + transcrites, jamais en pause,
        # jamais en digest, jamais ignorées (heures calmes / sans snapshot) —
        # une parole près des caméras mérite une lecture immédiate.
        if label == "speech":
            built = build_brief(ev, settings, env, load_lieux(), prefix="", state=state)
            brief, photo_son, fiche, meta = built
            msg_id, err = telegram_send(env, brief, photo_son, silent=False)
            if err:
                audit_trail(ev, "echec_envoi")
                queue_unsent(env, brief, photo_bytes=photo_son)
            else:
                audit_trail(ev, "alerte")
                hindsight_store(env, fiche, cam, "speech", meta["score"])
                last_sent[cam] = time.time()
                with open(os.path.join(HOME, "frigate", "alerts.log"), "a") as lf:
                    lf.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{cam}] {brief}\n")
                print(f"[alerts] envoyé (speech): {brief.splitlines()[0][:90]}")
            return
        if in_quiet_hours(settings.get("heures_calme")):
            audit_trail(ev, "ignore_heures_calme")
            return
        # Garde du poulailler : la nuit, alertes prédateur avec pause courte + préfixe
        prefix, pause = "", settings.get("temps_pause", 60)
        pou = settings.get("poulailler") or {}
        if (pou.get("enabled") and cam == pou.get("camera")
                and label in (pou.get("objets") or [])
                and in_quiet_hours(pou.get("heures"))):
            prefix = pou.get("message", "⚠️ Activité nocturne au poulailler") + "\n"
            pause = pou.get("temps_pause", 20)
        now = time.time()
        if now - last_sent.get(cam, 0) < pause:
            # Digest anti-spam : on met en attente pendant la pause
            state.setdefault("pending", {}).setdefault(cam, []).append(
                {"label": label, "score": round(ev.get("data", {}).get("score", 0), 2),
                 "h": time.strftime("%H:%M", time.localtime(ts)), "t": time.time()})
            # trace : l'event est couvert par un digest → le watchdog ne doit
            # PAS le compter comme « non notifié »
            audit_trail(ev, "digest_pause")
            return
        # Flush du digest : TOUT ce qui s'est accumulé pendant la pause (≥ 1).
        # Avant : si < 2, les events étaient JETÉS sans notification ni audit
        # → source des 🚨 watchdog « non notifié ».
        pending = state.get("pending", {}).pop(cam, [])
        if pending:
            from collections import Counter
            from frigate_alerts_helpers import cam_names
            noms = cam_names()
            counts = Counter(p["label"] for p in pending)
            detail = ", ".join(f"{v}× {OBJ_FR.get(k, k)}" for k, v in counts.items())
            lignes = "\n".join(f"  {p['h']} — {p['label']} ({int(p['score']*100)} %)"
                               for p in pending[-8:])
            dig = (f"⚡ Digest {noms.get(cam, cam)} — {len(pending)} événements en pause "
                   f"regroupés ({detail}) :\n{lignes}")
            m2, e2 = telegram_send(env, dig, silent=True)
            if not e2:
                hindsight_store(env, dig, cam, "digest", 0)
                with open(os.path.join(HOME, "frigate", "alerts.log"), "a") as lf:
                    lf.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{cam}] {dig}\n")
        # ⚡ Préchargement du clip EN PARALLÈLE de l'IA (fetch + transcodage ≈ 10 s,
        # indépendant de la description) — économise ~10 s sur chaque event avec clip
        clip_th = None
        _clip_box = {}

        def _get_clip(_ev=ev, _cam=cam):
            try:
                _clip_box["clip"] = fetch_clip(_cam, _ev["id"])
            except Exception as e:
                print(f"[alerts] clip (fond) KO: {str(e)[:60]}", file=sys.stderr)

        if (settings.get("clip") and ev.get("has_clip")
                and label in ("person", "car", "cat", "dog")):
            clip_th = threading.Thread(target=_get_clip, daemon=True)
            clip_th.start()

        built = build_brief(ev, settings, env, load_lieux(), prefix=prefix, state=state)
        if not built:
            return
        brief, photo, fiche, meta = built

        # Continuation : même sujet déjà décrit → une ligne silencieuse, pas de média
        if meta.get("continuation"):
            msg_id, err = telegram_send(env, brief, silent=True)
            if not err:
                audit_trail(ev, "suite")
                hindsight_store(env, fiche, cam, f"{label}_suite", meta["score"])
                with open(os.path.join(HOME, "frigate", "alerts.log"), "a") as lf:
                    lf.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{cam}] {brief}\n")
                last_sent[cam] = now
            else:
                audit_trail(ev, "echec_envoi")
                queue_unsent(env, brief)
            return

        # Filtre anti-bruit nocturne : insectes / araignées sur la lentille (faux positifs IR)
        if label in ("person", "car"):
            t = brief.lower()
            faux = any(k in t for k in ("insecte", "araignée", "araignee", "poussiè",
                                        "goutte", "moiteur", "toile d"))
            personne_absente = any(k in t for k in ("aucune personne", "aucun véhicule",
                                                    "aucun vehicule", "pas de personne"))
            if faux and personne_absente:
                print("[alerts] filtré: artefact lentille (insecte/poussière)")
                audit_trail(ev, "ignore_artefact")
                last_sent[cam] = now
                return

        # Niveaux : SONORE seulement pour ce qui compte, sinon silencieux
        nv = settings.get("niveaux") or {}
        sonore = (
            (nv.get("sonore_labels") and label in nv["sonore_labels"]
             and meta["score"] >= nv.get("sonore_score", 0.7))
            or (nv.get("sonore_heures") and in_quiet_hours(nv.get("sonore_heures")))
            or (nv.get("sonore_nouveaute") and meta["nouveaute"])
            or (prefix != "")  # poulailler nocturne
        )
        # un visage reconnu = membre de la famille → jamais de sonnerie
        if meta["face"]:
            sonore = False

        clip = None
        if clip_th is not None:
            clip_th.join(timeout=90)
            clip = _clip_box.get("clip")
            if clip is None:  # pas prêt/échec → photo seule, on ne bloque pas
                print("[alerts] clip non prêt à temps → envoi photo", file=sys.stderr)
        msg_id, err = telegram_send(env, brief, None if clip else photo,
                                    video_bytes=clip, silent=not sonore)
        if err:
            print(f"[alerts] erreur envoi: {err}", file=sys.stderr)
            audit_trail(ev, "echec_envoi")
            queue_unsent(env, brief, photo_bytes=photo)
        else:
            audit_trail(ev, "alerte")
            op = hindsight_store(env, fiche, ev["camera"], ev["label"], ev["data"]["score"])
            last_sent[cam] = now
            # Dossier de preuves : nuit + (inconnu ou personne) → copie horodatée
            if in_quiet_hours(nv.get("heures_preuve", "21:30-07:30")) and (
                    meta["nouveaute"] or (label == "person" and not meta["face"])):
                try:
                    d = os.path.join(HOME, "frigate", "preuves",
                                     time.strftime("%Y-%m-%d"))
                    os.makedirs(d, exist_ok=True)
                    base_f = time.strftime("%H%M%S", time.localtime(meta["start_time"]))
                    if clip:
                        open(os.path.join(d, f"{base_f}_{cam}_{label}.mp4"), "wb").write(clip)
                    elif photo:
                        open(os.path.join(d, f"{base_f}_{cam}_{label}.jpg"), "wb").write(photo)
                    open(os.path.join(d, f"{base_f}_{cam}_{label}.txt"), "w").write(fiche)
                except Exception as e:
                    print(f"[alerts] preuve KO: {str(e)[:60]}", file=sys.stderr)
            print(f"[alerts] envoyé: {brief.splitlines()[0][:90]}")
            with open(os.path.join(HOME, "frigate", "alerts.log"), "a") as lf:
                lf.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{cam}] {brief}\n")
    from concurrent.futures import ThreadPoolExecutor
    import threading as _th
    a_traiter = []
    for ev in events:
        if not ev.get("end_time"):
            continue  # en cours : retraité au prochain tick
        state["last_ts"] = max(state["last_ts"], ev.get("start_time", 0))
        a_traiter.append(ev)
    if a_traiter:
        # ⚡ Parallélisation : chaque event est traité en thread (pipeline
        # IO-bound : snapshot, IA, Telegram). Les rafales ne s'entassent plus.
        def _traiter_safe(e):
            try:
                _traiter(e)
            except Exception as ex:
                print(f"[alerts] event {e.get('id')} KO: {str(ex)[:120]}",
                      file=sys.stderr)
                try:
                    audit_trail(e, "echec_traitement")
                except Exception:
                    pass
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(_traiter_safe, a_traiter))
        state["last_sent"] = last_sent
        save_state(state)
    else:
        save_state(state)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        # mode test : re-traite un événement réel (--test <id>) ou le dernier disponible
        settings = load_settings()
        env = load_env_secrets()
        if len(sys.argv) > 2:
            events = [http_json(f"{FRIGATE_API}/api/events/{sys.argv[2]}")]
        else:
            events = http_json(f"{FRIGATE_API}/api/events?limit=1")
        settings = dict(settings, score_min=0)  # en test, on force le passage
        if not events:
            print("aucun événement disponible")
            return
        built = build_brief(events[0], settings, env, load_lieux())
        if not built:
            print("événement filtré (score/objets)")
            return
        brief, photo, fiche, meta = built
        test_ev = events[0]
        clip = (fetch_clip(test_ev["camera"], test_ev["id"])
                if settings.get("clip") and test_ev.get("has_clip") else None)
        msg_id, err = telegram_send(env, "[TEST] " + brief,
                                    None if clip else photo, video_bytes=clip)
        print("message_id:", msg_id, "erreur:", err, "| hindsight:",
              hindsight_store(env, fiche, test_ev["camera"], test_ev["label"], test_ev["data"]["score"]))
        if not err:
            with open(os.path.join(HOME, "frigate", "alerts.log"), "a") as lf:
                lf.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [test] {brief}\n")
        return
    print("[alerts] watcher démarré")
    # 🔎 précharge du modèle CLIP en tâche de fond (13 s sinon au 1er event)
    def _precharge_clip():
        try:
            import importlib.util as _ilu2
            _spec2 = _ilu2.spec_from_file_location(
                "frigate_caract", f"{HOME}/frigate/frigate_caract.py")
            _fc2 = _ilu2.module_from_spec(_spec2)
            _spec2.loader.exec_module(_fc2)
            _fc2.Caract.instance()
            print("[alerts] CLIP préchargé ✔")
        except Exception as e:
            print(f"[alerts] précharge CLIP KO: {str(e)[:80]}", file=sys.stderr)
    threading.Thread(target=_precharge_clip, daemon=True).start()
    # 🎯 Alertes pilotées par les DÉTECTIONS Frigate en temps réel : le
    # websocket /ws publie un topic « events » dès que Frigate détecte un
    # objet — le traitement (brief, CLIP, LPR, Hindsight) part immédiatement,
    # sans attendre la fin de l'événement ni un cycle de polling. Un filet de
    # sécurité (60 s) rattrape tout ce qui aurait pu être manqué pendant une
    # coupure websocket / restart.
    _proc_lock = threading.Lock()
    _last_run = {"t": 0.0}

    def _process_safe(force=False):
        if not force and time.time() - _last_run["t"] < 1.5:
            return
        if not _proc_lock.acquire(blocking=False):
            return
        try:
            _last_run["t"] = time.time()
            process_once()
        except Exception as e:
            print(f"[alerts] {str(e)[:120]}", file=sys.stderr)
        finally:
            _proc_lock.release()

    def _ws_watcher():
        while True:
            try:
                wsc = websocket.create_connection("ws://127.0.0.1:5000/ws", timeout=10)
                wsc.settimeout(60)
                print("[alerts] websocket Frigate connecté — alertes en temps réel")
                while True:
                    try:
                        m = wsc.recv()
                    except websocket.WebSocketTimeoutException:
                        _process_safe(force=True)  # filet toutes les 60 s
                        continue
                    try:
                        d = json.loads(m)
                    except Exception:
                        continue
                    if d.get("topic") in ("events", "reviews"):
                        time.sleep(2)  # laisse Frigate poser le snapshot
                        _process_safe()
            except Exception as e:
                print(f"[alerts] ws reconnect: {str(e)[:60]}", file=sys.stderr)
                time.sleep(5)

    threading.Thread(target=_ws_watcher, daemon=True).start()
    while True:
        _process_safe(force=True)
        time.sleep(60)


if __name__ == "__main__":
    main()
