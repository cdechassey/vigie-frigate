"""frigate_intel.py — briques partagées du système de surveillance v2.
Secrets: tout vient de ~/.hermes/.env, jamais en clair dans les logs."""
import json, os, urllib.request

ENV_FILE = os.path.expanduser("~/.hermes/.env")
KNOWN_FILE = os.path.expanduser("~/frigate/known_objects.yml")


def _env():
    env = {}
    for line in open(ENV_FILE):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip()
    return env


def hindsight_recall(query, limit=5):
    """[{text, occurred_at}] des souvenirs Hindsight les plus pertinents."""
    env = _env()
    req = urllib.request.Request(
        f"{env['HINDSIGHT_API_URL'].strip()}/v1/default/banks/Hermes/memories/recall",
        data=json.dumps({"query": query}).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {env['HINDSIGHT_API_KEY'].strip()}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read())
    out = []
    for m in d.get("results", [])[:limit]:
        text = (m.get("text") or m.get("content") or "").strip()
        if text:
            out.append({"text": text, "occurred_at": m.get("occurred_at")})
    return out


def bonsai_text(prompt, env=None, max_tokens=400, timeout=120):
    """Appel Bonsai en mode texte. Repli OpenRouter si le local est down."""
    env = env or _env()
    backends = [
        ("http://127.0.0.1:8080/v1/chat/completions",
         env.get("HERMES_PROVIDER_BONSAI_7DD7122A_API_KEY", ""),
         "bonsai-2.5-27b-uncensored-super", max_tokens),
        ("https://openrouter.ai/api/v1/chat/completions",
         env.get("OPENROUTER_API_KEY", ""), "google/gemini-2.5-flash-lite", max_tokens),
    ]
    for url, key, model, toks in backends:
        if not key:
            continue
        payload = json.dumps({"model": model,
                              "messages": [{"role": "user", "content": prompt}],
                              "max_tokens": toks}).encode()
        if "127.0.0.1:8080" in url:
            # ⚡ thinking OFF : sinon le reasoning épuise les tokens et content
            # reste vide (leçon du 11/12 — 44 s → 5 s et réponses réelles)
            payload = json.dumps({"model": model,
                                  "messages": [{"role": "user", "content": prompt}],
                                  "max_tokens": toks,
                                  "chat_template_kwargs": {"enable_thinking": False}}).encode()
        req = urllib.request.Request(url, data=payload, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                resp = json.loads(r.read())
            text = resp["choices"][0]["message"]["content"].strip()
            if text:
                return text
        except Exception:
            continue
    return None


def classify_known(desc, kind="vehicules"):
    """Compare une description d'objet (Bonsai) aux objets connus.
    Retourne (est_nouveau: bool, info: str) — info = description courte si nouveau."""
    import yaml
    kb = yaml.safe_load(open(KNOWN_FILE)) or {}
    known = kb.get(kind) or []
    if not known:
        return True, desc[:120]
    listing = "\n".join(f"- {k['desc']}" for k in known)
    prompt = (f"Objets déjà connus sur cette propriété :\n{listing}\n\n"
              f"Nouvel objet observé : « {desc[:300]} »\n\n"
              "Est-ce le MÊME objet qu'un de la liste (même véhicule, même apparence stable) ? "
              "Réponds STRICTEMENT sur une ligne, sans rien d'autre : "
              "'CONNU: <nom>' ou 'NOUVEAU: <courte description pour la base de connaissances>'.")
    rep = bonsai_text(prompt, max_tokens=120)
    if not rep:
        return None, "IA indisponible"
    rep = rep.strip().strip('"').splitlines()[0]
    if rep.upper().startswith("NOUVEAU"):
        return True, rep.split(":", 1)[1].strip()
    if rep.upper().startswith("CONNU"):
        return False, rep.split(":", 1)[1].strip()
    return None, rep  # réponse inattendue : ne pas trancher


def learn_object(desc, kind="vehicules"):
    """Ajoute un objet à la base de connaissances (idempotent)."""
    import yaml
    kb = yaml.safe_load(open(KNOWN_FILE)) or {kind: []}
    kb.setdefault(kind, [])
    d = desc.lower().strip()
    for k in kb[kind]:
        if k["desc"].lower().strip() == d:
            return False
    kb[kind].append({"desc": desc, "ajoute": time.strftime("%Y-%m-%d")})
    with open(KNOWN_FILE, "w") as f:
        yaml.safe_dump(kb, f, allow_unicode=True, sort_keys=False)
    return True


import time  # noqa: E402  (utilisé par learn_object)
