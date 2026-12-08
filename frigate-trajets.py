#!/usr/bin/python3
"""frigate-trajets.py — reconstitution de trajets inter-caméras depuis Hindsight.

Usage :
  frigate-trajets.py --jour 08/12/2026        # trajets d'une journée
  frigate-trajets.py --ask "question ..."     # question en langage naturel (7 jours)
"""
import argparse, json, re, sys, time, urllib.request

sys.path.insert(0, "/home/cyril/frigate")
from frigate_intel import hindsight_recall, bonsai_text, _env
from frigate_alerts_helpers import CAMS

H_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4}) à (\d{1,2})\s*h\s*(\d{2})")


def collecte(jour=None, limit_par_cam=30):
    fiches = []
    for cam in CAMS:
        q = f"surveillance {cam}" if not jour else f"surveillance {cam} événements"
        try:
            fiches.extend(hindsight_recall(q, limit=limit_par_cam))
        except Exception:
            continue
    if jour:
        # filtre par date parseable ("le 08/12/2026 à ...")
        j = jour.zfill(8)  # 8/12/2026 -> 08/12/2026 si format classique
        d_, m_, y_ = (j.split("/") + [""] * 3)[:3]
        def _match(txt):
            return f"{d_.zfill(2)}/{m_.zfill(2)}/{y_}" in txt
        fiches = [f for f in fiches if _match(f["text"])]
    return fiches


def parse_ts(text):
    m = H_RE.search(text)
    if not m:
        return None
    d, mo, y, h, mi = map(int, m.groups())
    try:
        return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))
    except Exception:
        return None


def trajets(fiches, fenetre_s=900):
    parsed = []
    for f in fiches:
        ts = parse_ts(f["text"])
        if ts:
            parsed.append((ts, f["text"]))
    parsed.sort()
    groupes = []
    for ts, txt in parsed:
        if groupes and ts - groupes[-1][-1][0] <= fenetre_s:
            groupes[-1].append((ts, txt))
        else:
            groupes.append([(ts, txt)])
    return groupes


def affiche(groupes):
    if not groupes:
        print("aucun événement retrouvé pour cette période")
        return
    for g in groupes:
        print(f"--- Activité {time.strftime('%Hh%M', time.localtime(g[0][0]))}")
        for ts, txt in g:
            # première ligne utile de la fiche
            ligne = txt.split("\n", 1)[0][:160]
            print("  •", ligne)


def ask(question, jours=7):
    fiches = collecte(limit_par_cam=20)
    corpus = "\n".join(f["text"][:400] for f in fiches)[:8000]
    prompt = (
        "Tu réponds aux questions du propriétaire sur les événements captés par ses "
        "caméras de surveillance. Extraits chronologiques des fiches enregistrées :\n"
        f"{corpus}\n\nQuestion : {question}\n"
        "Réponds en français, factuel, en citant les heures et les caméras. "
        "Si l'information n'existe pas dans les extraits, dis-le simplement.")
    print(bonsai_text(prompt, max_tokens=600))


def img_search(query, limit=6):
    """Recherche visuelle sémantique Frigate (embeddings des snapshots)."""
    req = urllib.request.Request(
        f"http://127.0.0.1:5000/api/events/search?query={urllib.parse.quote(query)}"
        f"&limit={limit}&include_thumbnails=0",
        headers={"x-api-key": _env().get("FRIGATE_API_KEY", "")})
    with urllib.request.urlopen(req, timeout=30) as r:
        evs = json.loads(r.read())
    if not evs:
        print("aucun résultat pour cette recherche")
        return
    print(f"{len(evs)} résultats pour « {query} » :")
    for e in evs:
        t = time.strftime("%d/%m %H:%M", time.localtime(e.get("start_time", 0)))
        print(f"  {t}  {e.get('camera')}  {e.get('label')} "
              f"({int((e.get('data') or {}).get('score', 0)*100)} %)  "
              f"id={e.get('id')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--jour", help="jj/mm/aaaa")
    ap.add_argument("--ask", help="question en langage naturel")
    ap.add_argument("--img", help="recherche visuelle (ex: 'camion jaune')")
    args = ap.parse_args()
    if args.ask:
        ask(args.ask)
    elif args.img:
        import urllib.parse
        img_search(args.img)
    else:
        affiche(trajets(collecte(jour=args.jour)))
