#!/usr/bin/python3
"""frigate-briefs.py — briefs périodiques du système de surveillance.

  --matin    : résumé des 24 dernières heures (timer 8h00)
  --hebdo    : heatmap détections/caméra/heure des 7 derniers jours (timer dimanche 20h)
"""
import argparse, base64, importlib.util, json, os, sys, time, urllib.request

sys.path.insert(0, "/home/cyril/frigate")
from frigate_intel import hindsight_recall, bonsai_text, _env
from frigate_alerts_helpers import CAMS, cam_names

_spec = importlib.util.spec_from_file_location("fa", "/home/cyril/frigate/frigate-alerts.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
load_env_secrets, telegram_send, FRIGATE_API, http_json = (
    _mod.load_env_secrets, _mod.telegram_send, _mod.FRIGATE_API, _mod.http_json)
HOME = "/home/cyril"  # utilisé pour presence.json dans brief_matin


def corpus_24h(limit_par_cam=20):
    """Fiches surveillance des dernières 24 h, triées chronologiquement."""
    fiches = []
    now = time.time()
    for cam in CAMS:
        try:
            for f in hindsight_recall(f"surveillance {cam} événements", limit=limit_par_cam):
                fiches.append(f)
        except Exception:
            continue
    def ts(f):
        import re
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4}) à (\d{1,2})\s*h\s*(\d{2})", f["text"])
        if not m:
            return 0
        d, mo, y, h, mi = map(int, m.groups())
        try:
            return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))
        except Exception:
            return 0
    fiches.sort(key=ts)
    cutoff = now - 24 * 3600
    return [f for f in fiches if ts(f) >= cutoff]


def brief_matin():
    env = load_env_secrets()
    fiches = corpus_24h()
    # présences famille reconnues des 24 h (visages identifiés)
    pres_lignes = ""
    try:
        pres = json.load(open(os.path.join(HOME, "frigate", "presence.json")))
        cutoff = time.time() - 24 * 3600
        rec = [p for p in pres if p.get("when", 0) >= cutoff]
        if rec:
            pres_lignes = "👨‍👩‍👧 Présences reconnues :\n" + "\n".join(
                f"  {p['who']} — {time.strftime('%H:%M', time.localtime(p['when']))} "
                f"({p.get('nom', p.get('cam'))})" for p in rec[-6:])
    except Exception:
        pass
    if not fiches and not pres_lignes:
        telegram_send(env, "🌙 Nuit calme — aucun événement ni présence captés en 24 h.")
        return
    corpus = "\n".join(f["text"][:350] for f in fiches)[:8000]
    synthese = bonsai_text(
        f"Données des 24 dernières heures (fiches surveillance) :\n{corpus}\n\n"
        "Rédige un brief matinal en français, max 80 mots, style Telegram : "
        "ce qui s'est passé, points notables (inconnus, plaques, visages), "
        "anomalies éventuelles. Sans préambule.",
        env=env, max_tokens=400)
    n = len(fiches)
    inconnus = sum(1 for f in fiches if "JAMAIS VU" in f["text"])
    entete = f"☀️ Brief des 24 dernières heures — {n} événements, dont {inconnus} objet(s) inconnu(s)."
    corps = entete + ("\n\n" + pres_lignes if pres_lignes else "") + ("\n\n" + (synthese or "") if synthese else "")
    telegram_send(env, corps.strip())


def heatmap_hebdo():
    env = load_env_secrets()
    after = int(time.time()) - 7 * 24 * 3600
    events = http_json(f"{FRIGATE_API}/api/events?after={after}&limit=1000") or []
    noms = cam_names()
    cams = sorted({e.get("camera") for e in events if e.get("camera")})
    if not cams:
        telegram_send(env, "Aucun événement cette semaine — pas de heatmap.")
        return
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    grid = np.zeros((len(cams), 24))
    for e in events:
        c = e.get("camera")
        h = time.localtime(e.get("start_time", 0)).tm_hour
        if c in cams:
            grid[cams.index(c), h] += 1
    fig, ax = plt.subplots(figsize=(9, 0.55 * len(cams) + 1.6), dpi=110)
    im = ax.imshow(grid, aspect="auto", cmap="YlOrRd")
    ax.set_xticks(range(24))
    ax.set_xticklabels([f"{h:02d}" for h in range(24)], fontsize=7)
    ax.set_yticks(range(len(cams)))
    ax.set_yticklabels([noms.get(c, c) for c in cams], fontsize=9)
    ax.set_title("Détections par caméra et heure — 7 derniers jours")
    fig.colorbar(im, ax=ax, label="événements")
    fig.tight_layout()
    path = "/tmp/heatmap_semaine.png"
    fig.savefig(path)
    with open(path, "rb") as f:
        telegram_send(env, "📊 Recap hebdo des caméras.", photo_bytes=f.read())


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--matin", action="store_true")
    ap.add_argument("--hebdo", action="store_true")
    args = ap.parse_args()
    if args.hebdo:
        heatmap_hebdo()
    elif args.matin:
        brief_matin()
    else:
        print(__doc__)
