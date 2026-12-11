#!/usr/bin/env python3
"""Interface d'étiquetage des voix — http://192.168.0.190:8890

Liste les events speech de Frigate, diarise chaque extrait (N voix), affiche la
timeline des segments par locuteur ; l'utilisateur nomme chaque voix, ce qui
consolide les profils d'empreintes (voix_intel.py) utilisés par frigate-alerts.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import voix_intel

PORT = 8890
FRIGATE_API = "http://127.0.0.1:5000"
WAV_DIR = "/home/cyril/frigate/media/voix"
HOME2 = "/home/cyril"
envd = {}
for line in open('/home/cyril/frigate/.env'):
    if '=' in line and not line.strip().startswith('#'):
        k, v = line.strip().split('=', 1); envd[k.strip()] = v.strip()
API_KEY = envd.get('FRIGATE_API_KEY', envd.get('API_KEY', ''))

os.makedirs(WAV_DIR, exist_ok=True)

PAGE = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<title>Étiquetage des voix — Vigie</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:system-ui,sans-serif;max-width:880px;margin:0 auto;padding:16px;background:#111;color:#eee}
h1{font-size:1.3em} h2{font-size:1.05em;margin-top:28px;color:#9cf}
.card{background:#1c1c1e;border-radius:10px;padding:12px 14px;margin:10px 0}
.meta{color:#aaa;font-size:.85em}
audio{width:100%;margin:8px 0}
input{padding:7px 10px;border-radius:6px;border:1px solid #444;background:#2a2a2c;color:#eee;font-size:1em}
button{padding:7px 14px;border-radius:6px;border:0;background:#2f6fed;color:#fff;cursor:pointer;font-size:1em}
button.gris{background:#555}
.trans{margin-top:6px;font-style:italic;color:#ccc;display:none}
.timeline{display:flex;height:34px;border-radius:6px;overflow:hidden;margin:8px 0;gap:2px}
.seg{cursor:pointer;min-width:8px;display:flex;align-items:center;justify-content:center;
     font-size:.72em;color:#fff;font-weight:600;overflow:hidden;white-space:nowrap}
.seg.v0{background:#2f6fed}.seg.v1{background:#e08c3c}.seg.v2{background:#38a169}.seg.v3{background:#b060c0}
.vrow{display:flex;gap:8px;align-items:center;margin:6px 0;flex-wrap:wrap}
.dot{width:14px;height:14px;border-radius:4px;flex:none}
.dot.v0{background:#2f6fed}.dot.v1{background:#e08c3c}.dot.v2{background:#38a169}.dot.v3{background:#b060c0}
.vtxt{color:#ccc;font-size:.9em}
.ok{color:#6f6;font-weight:bold}
.vide{color:#888;font-style:italic}
.stats{display:flex;gap:10px;flex-wrap:wrap}
.stat{background:#1c1c1e;border-radius:8px;padding:8px 14px;font-size:.9em}
.segtext{color:#aaa;font-size:.82em;font-style:italic}
</style></head><body>
<h1>🎙️ Étiquetage des voix — <a href="/historique" style="color:#9cf">📜 Historique</a></h1>
<p class="meta">Chaque extrait est découpé en segments de parole, regroupés par voix (couleurs).
Clique un segment pour l'écouter seul + voir ce qui y est dit. Nomme chaque voix → les profils
se consolident et les alertes identifieront les locuteurs.</p>
<h2>Profils</h2><div class="stats" id="stats"></div>
<h2>À nommer</h2><div id="liste"><span class="vide">chargement…</span></div>
<script>
const NOMS = @NOMS@;
const lecteur = new Audio();
async function j(u){ return (await fetch(u)).json(); }
async function charger(){
  const evs = await j('/events'); const lab = await j('/labels');
  const stats = await j('/stats');
  document.getElementById('stats').innerHTML = Object.keys(stats).length
    ? Object.entries(stats).map(([n,s])=>`<div class="stat"><b>${n}</b> — ${s.n} fenêtres, maj ${s.maj}</div>`).join('')
    : '<span class="vide">aucun profil — commence par nommer une voix</span>';
  const restants = evs.filter(e => !lab[e.id]);
  document.getElementById('liste').innerHTML = restants.length ? restants.map(e =>
    `<div class="card" id="c${e.id}">
      <div class="meta">${e.h} — ${e.cam_nom} — score ${e.score}%</div>
      <div><button class="gris" onclick="transcrire('${e.id}')">💬 Transcrire tout</button>
      <div class="trans" id="t${e.id}"></div></div>
      <div class="timeline" id="tl${e.id}"><span class="vide">diarisation…</span></div>
      <div id="vr${e.id}"><span class="vide">chargement segments…</span></div>
      <div style="margin-top:6px"><button class="gris" onclick="nomTout('${e.id}')">Tout = une seule personne</button>
      <button class="gris" onclick="nomBruit('${e.id}')">Bruit/artefact</button></div>
    </div>`).join('')
    : '<span class="vide">tout est étiqueté — les nouveaux events speech apparaîtront ici</span>';
  const dl = document.createElement('datalist'); dl.id='noms';
  dl.innerHTML = NOMS.map(n=>`<option value="${n}">`).join('');
  document.body.appendChild(dl);
  restants.forEach(e => chargerSegs(e.id));
}
async function chargerSegs(id){
  try {
    const segs = await j('/segments/'+id);
    const lab = await j('/labels/'+id);
    if(!segs.length){ document.getElementById('vr'+id).innerHTML = '<span class="vide">aucun segment de parole détecté</span>'; return; }
    document.getElementById('tl'+id).innerHTML = segs.map(s =>
      `<div class="seg v${s.v%4}" style="flex-grow:${(s.e-s.s).toFixed(2)}"
        title="Voix ${s.v+1} (${(s.e-s.s).toFixed(1)} s)"
        onclick="clic('${id}',${s.s},${s.e},${s.v})">V${s.v+1}</div>`).join('');
    const voix = [...new Set(segs.map(s=>s.v))].sort((a,b)=>a-b);
    const labv = (lab && typeof lab === 'object' && !(lab instanceof Array)) ? lab : {};
    document.getElementById('vr'+id).innerHTML = voix.map(v => {
      const nom = labv['v'+v];
      const duree = segs.filter(s=>s.v===v).reduce((a,s)=>a+(s.e-s.s),0).toFixed(1);
      if(nom) return `<div class="vrow"><div class="dot v${v%4}"></div><span class="vtxt">Voix ${v+1} (${duree} s)</span><span class="ok">✓ ${nom==='__bruit__'?'bruit':nom}</span></div>`;
      return `<div class="vrow"><div class="dot v${v%4}"></div><span class="vtxt">Voix ${v+1} (${duree} s)</span>
        <input list="noms" id="n${id}_${v}" placeholder="Qui parle ? ex: Cyril" style="width:190px">
        <button onclick="nomVoice('${id}',${v})">Enregistrer</button>
        <button class="gris" onclick="nomVoiceBruit('${id}',${v})">Bruit</button>
        <span class="segtext" id="tx${id}_${v}"></span></div>`;
    }).join('');
  } catch(e){ document.getElementById('vr'+id).innerHTML = '<span class="vide">segmentation indisponible</span>'; }
}
function clic(id, s, e, v){
  lecteur.pause(); lecteur.src = '/audio/'+id+'#t='+s+','+e; lecteur.play();
  const el = document.getElementById('tx'+id+'_'+v);
  if(el){ el.textContent = '…'; j('/transcrit/'+id+'?s='+s+'&e='+e).then(r =>
    el.textContent = r.txt ? '« '+r.txt+' »' : ''); }
}
async function transcrire(id){
  const el = document.getElementById('t'+id); el.style.display='block'; el.textContent='transcription en cours…';
  const r = await j('/transcrit/'+id);
  el.textContent = r.txt ? '« '+r.txt+' »' : '(aucune parole intelligible)';
}
async function post(body){ return (await fetch('/nom', {method:'POST',
  headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)})).json(); }
async function nomVoice(id, v){
  const n = document.getElementById('n'+id+'_'+v).value.trim();
  if(!n){ alert('entre un nom'); return; }
  const r = await post({id, v, nom: n});
  if(r.ok){ chargerSegs(id); charger(); } else alert('erreur : '+r.err);
}
async function nomVoiceBruit(id, v){ await post({id, v, nom: '__bruit__'}); chargerSegs(id); }
async function nomTout(id){
  const n = prompt('Un seul locuteur sur tout le — son nom ?');
  if(!n) return;
  const r = await post({id, nom: n});
  if(r.ok){ charger(); } else alert('erreur : '+r.err);
}
async function nomBruit(id){ await post({id, nom: '__bruit__'}); charger(); }
charger(); setInterval(()=>{ if(!document.querySelector('audio:hover')) charger(); }, 60000);
</script></body></html>"""


def frigate_speech_events():
    url = f"{FRIGATE_API}/api/events?label=speech&limit=200"
    req = urllib.request.Request(url, headers={"x-api-key": API_KEY})
    try:
        evs = json.loads(urllib.request.urlopen(req, timeout=15).read())
    except Exception:
        return []
    lieux = {}
    try:
        import yaml
        y = yaml.safe_load(open('/home/cyril/frigate/lieux.yml'))
        lieux = (y.get('cameras') or {})
    except Exception:
        pass
    out = []
    for e in sorted(evs, key=lambda x: x['start_time'], reverse=True):
        eid = e['id']
        # transcription déjà connue ? cache local d'abord, puis fiche Hindsight
        txt = None
        cache = os.path.join(WAV_DIR, eid.replace('/', '_') + ".txt")
        if os.path.exists(cache):
            txt = open(cache).read().strip() or None
        else:
            try:
                _fiche, txt = hinds_match(e['start_time'])
                if txt:
                    open(cache, 'w').write(txt)
            except Exception:
                pass
        out.append({"id": eid,
                    "h": time.strftime('%d/%m %H:%M', time.localtime(e['start_time'])),
                    "cam": e['camera'],
                    "cam_nom": (lieux.get(e['camera'], {}) or {}).get('nom', e['camera']),
                    "score": int((e.get('data') or {}).get('score', 0) * 100),
                    "txt": txt})
    return out


def wav_path(event_id):
    p = os.path.join(WAV_DIR, event_id.replace('/', '_') + ".wav")
    if os.path.exists(p) and os.path.getsize(p) > 2000:
        return p
    # extraire depuis le clip (16 kHz mono)
    req = urllib.request.Request(f"{FRIGATE_API}/api/events/{event_id}/clip.mp4",
                                 headers={"x-api-key": API_KEY})
    data = urllib.request.urlopen(req, timeout=30).read()
    mp4 = p + ".tmp.mp4"
    open(mp4, 'wb').write(data)
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", mp4,
                        "-map", "0:a:0", "-ar", "16000", "-ac", "1", p],
                       capture_output=True, timeout=60)
    os.unlink(mp4)
    return p if r.returncode == 0 else None


def segments_cached(event_id):
    """Diarisation avec cache disque (empreintes incluses pour label_voice)."""
    p = os.path.join(WAV_DIR, event_id.replace('/', '_') + ".seg.json")
    if os.path.exists(p):
        try:
            return json.load(open(p))
        except Exception:
            pass
    wp = wav_path(event_id)
    if not wp:
        return []
    segs = voix_intel.segmenter(wp)
    if segs:
        tmp = p + ".tmp"
        json.dump(segs, open(tmp, "w"))
        os.replace(tmp, p)
    return segs


def hinds_fiches():
    """Fiches audio/speech de Hindsight (cache 10 min, fichier JSON)."""
    import calendar
    p = os.path.join(WAV_DIR, "hindsight_fiches.json")
    now = time.time()
    try:
        c = json.load(open(p))
        if now - c.get("ts", 0) < 600:
            return c.get("fiches", [])
    except Exception:
        c = {"ts": 0, "fiches": []}
    envh = {}
    for line in open('/home/cyril/.hermes/.env'):
        if '=' in line and not line.strip().startswith('#'):
            k, v = line.strip().split('=', 1); envh[k.strip()] = v.strip()
    KEY = envh.get('HINDSIGHT_API_KEY', '')
    fiches = []
    if KEY:
        try:
            for offset in range(0, 4000, 200):
                req = urllib.request.Request(
                    f"http://127.0.0.1:8888/v1/default/banks/Hermes/memories/list"
                    f"?limit=200&offset={offset}",
                    headers={'Authorization': f'Bearer {KEY}'})
                items = json.loads(urllib.request.urlopen(req, timeout=30).read()).get('items', [])
                if not items:
                    break
                last = items[-1].get('date', '')
                for m in items:
                    t = m.get('text', '')
                    low = t.lower()
                    if (t.startswith('Audio ') or 'parole détectée' in low
                            or 'voix' in low and 'détect' in low):
                        fiches.append({"date": m.get('date', ''), "text": t[:600]})
                if last and last[:10] < time.strftime('%Y-%m-%d', time.gmtime(now - 7 * 86400)):
                    break
        except Exception as e:
            print(f"[voix] hindsight list KO: {str(e)[:80]}", file=sys.stderr)
    json.dump({"ts": now, "fiches": fiches}, open(p, 'w'), ensure_ascii=False)
    return fiches


def _parse_fiche_epoch(date_str):
    """Époque d'une date de fiche — interprétée UTC ET heure locale (les fiches
    anciennes sont en UTC, les récentes en heure de Paris)."""
    import calendar
    from datetime import datetime
    s = date_str.replace('T', ' ')[:19]
    try:
        dt = datetime.strptime(s, '%Y-%m-%d %H:%M:%S')
        return calendar.timegm(dt.timetuple()), time.mktime(dt.timetuple())
    except Exception:
        return None, None


def hinds_match(start_epoch, extract=True):
    """Fiche Hindsight la plus proche (±150 s) de l'event. Parmi les fiches à
    équidistance, priorité à celles contenant une transcription exploitable.
    Retourne (fiche, transcription_ou_None)."""
    candidates = []
    for f in hinds_fiches():
        eu, el = _parse_fiche_epoch(f['date'])
        for e in (eu, el):
            if e and abs(e - start_epoch) <= 150:
                candidates.append((abs(e - start_epoch), f))
                break
    if not candidates:
        return None, None
    import re as _re
    def extrait(fiche):
        m = _re.search(r'«\s*(.+?)\s*»', fiche, _re.S)
        if not m:
            m = _re.search(r"'(.{15,250}?)'", fiche)
        if not m:
            return None
        txt = m.group(1).strip()
        low = txt.lower()
        # junk whisper connu : sous-titrage, boucles, paraphes en capitales
        if ('sous-titrage' in low or 'amara' in low
                or (len(txt) > 30 and sum(1 for c in txt if c.isupper()) / len(txt) > 0.6)):
            return None
        return txt
    candidates.sort(key=lambda x: x[0])
    for _dt, f in candidates:
        txt = extrait(f['text']) if extract else None
        if txt:
            return f['text'], txt
    return candidates[0][1]['text'], None


def http_event_start(event_id):
    """start_time d'un event Frigate (petit cache 60 s pour éviter le spam API)."""
    global _EVT_START
    try:
        c = _EVT_START
        now = time.time()
        if now - c.get('ts', 0) < 60 and event_id in c.get('vals', {}):
            return c['vals'][event_id]
        req = urllib.request.Request(f"{FRIGATE_API}/api/events/{event_id}",
                                     headers={"x-api-key": API_KEY})
        e = json.loads(urllib.request.urlopen(req, timeout=15).read())
        st = e.get('start_time')
        c.setdefault('vals', {})[event_id] = st
        c['ts'] = now
        return st
    except Exception as ex:
        print(f"[voix] event_start KO: {str(ex)[:70]}", file=sys.stderr)
        return None


_EVT_START = {"ts": 0, "vals": {}}


def transcrire(event_id, s=None, e=None):
    """Ordre : cache .txt → fiche Hindsight (rapprochement horaire) → whisper
    large-v3 dans le conteneur (résultat remis en cache)."""
    suffix = f"_{s}_{e}" if (s is not None and e is not None) else ""
    cache = os.path.join(WAV_DIR, event_id.replace('/', '_') + suffix + ".txt")
    if os.path.exists(cache):
        return open(cache).read().strip()
    # hors transcription par segment : tenter Hindsight d'abord (gratuit, instantané)
    if s is None and e is None:
        try:
            st = http_event_start(event_id)
            if st:
                fiche, txt = hinds_match(st)
                if txt:
                    open(cache, 'w').write(txt)
                    return txt
        except Exception as ex:
            print(f"[voix] hindsight match KO: {str(ex)[:80]}", file=sys.stderr)
    wp = wav_path(event_id)
    if not wp:
        return None
    if s is not None and e is not None:
        cut = wp.replace(".wav", f"{suffix}.wav")
        if not os.path.exists(cut):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(s),
                            "-to", str(e), "-i", wp, cut], capture_output=True, timeout=60)
        src = cut
    else:
        src = wp
    # ⚡ Voie rapide : daemon résident frigate-whisperd (modèle préchargé)
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:8124/transcribe",
            data=json.dumps({"wav": src, "language": "fr"}).encode(),
            headers={"Content-Type": "application/json"})
        rep = json.loads(urllib.request.urlopen(req, timeout=180).read())
        txt = (rep.get("text") or "").strip()
        if txt:
            open(cache, 'w').write(txt)
        return txt or None
    except Exception:
        pass  # daemon KO → fallback docker exec (lent)
    code = ("import sys, tempfile, os\n"
            "from faster_whisper import WhisperModel\n"
            "m = WhisperModel('large-v3', device='cpu', compute_type='int8', "
            "download_root='/config/model_cache')\n"
            "data = sys.stdin.buffer.read()\n"
            "tf = tempfile.NamedTemporaryFile(suffix='.wav', delete=False)\n"
            "tf.write(data); tf.close()\n"
            "segs, info = m.transcribe(tf.name, language='fr', beam_size=1, vad_filter=True)\n"
            "print(' '.join(s.text for s in segs).strip())\n"
            "os.unlink(tf.name)\n")
    with open(src, 'rb') as f:
        r = subprocess.run(["docker", "exec", "-i", "frigate", "python3", "-c", code],
                           stdin=f, capture_output=True, text=True, timeout=180)
    txt = (r.stdout or "").strip()
    if txt:
        open(cache, 'w').write(txt)
    return txt or None


PAGE_HIST = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<title>Historique — Vigie</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:system-ui,sans-serif;max-width:880px;margin:0 auto;padding:16px;background:#111;color:#eee}
h1{font-size:1.3em} h2{font-size:1.05em;margin-top:28px;color:#9cf}
input{padding:8px 12px;border-radius:6px;border:1px solid #444;background:#2a2a2c;color:#eee;font-size:1em;width:60%}
.ligne{background:#1c1c1e;border-radius:8px;padding:8px 12px;margin:6px 0;font-size:.9em}
.h{color:#888;font-size:.8em;font-family:monospace}
.cam{color:#9cf;font-weight:600}
button{padding:5px 10px;border-radius:6px;border:0;background:#555;color:#fff;cursor:pointer;font-size:.85em}
.trans{font-style:italic;color:#ccc}
.jour{color:#f8c44c;font-weight:700;margin:18px 0 6px;font-size:.95em}
.vide{color:#888;font-style:italic}
audio{width:100%;margin:4px 0}
</style></head><body>
<h1>📜 Historique — <a href="/" style="color:#9cf">🎙️ Étiquetage</a></h1>
<input id="q" placeholder="filtre : mot, caméra, label…" oninput="filtre()">
<h2>Notifications envoyées</h2><div id="notifs"><span class="vide">chargement…</span></div>
<h2>Extraits de parole</h2><div id="speech"><span class="vide">chargement…</span></div>
<script>
async function j(u){ return (await fetch(u)).json(); }
function esc(s){ return (s||'').replace(/</g,'&lt;'); }
async function charger(){
  const notifs = await j('/notiflog');
  let html = ''; let jour = '';
  for(const n of notifs){
    const j2 = n.h.slice(0,5);
    if(j2 !== jour){ jour = j2; html += `<div class="jour">${n.h.slice(8,10)}/${n.h.slice(5,7)}</div>`; }
    html += `<div class="ligne" data-q="${esc(n.txt.toLowerCase())}">
      <div class="h">${n.h.slice(11,16)} <span class="cam">[${esc(n.cam)}]</span></div>${esc(n.txt)}</div>`;
  }
  document.getElementById('notifs').innerHTML = html || '<span class="vide">aucune notification enregistrée</span>';
  const evs = await j('/events?limit=300');
  document.getElementById('speech').innerHTML = evs.length ? evs.map(e => {
    const q = esc((e.cam_nom+' '+e.h+' '+(e.txt||'')).toLowerCase());
    const tr = e.txt ? `<div class="trans" id="t${e.id}">« ${esc(e.txt)} »</div>`
      : `<div class="trans" id="t${e.id}"></div>
         <button onclick="trans('${e.id}', this)">💬 Transcrire</button>`;
    return `<div class="ligne" data-q="${q}">
      <div class="h">${e.h} <span class="cam">[${esc(e.cam_nom)}]</span> score ${e.score}%</div>
      <audio controls preload="none" src="/audio/${e.id}" style="max-width:420px"></audio>
      ${tr}</div>`; }).join('')
    : '<span class="vide">aucun extrait</span>';
}
async function trans(id, btn){
  const el = document.getElementById('t'+id); el.textContent = '…';
  const r = await j('/transcrit/'+id);
  el.textContent = r.txt ? '« '+r.txt+' »' : '(pas de parole intelligible)';
}
function filtre(){
  const q = document.getElementById('q').value.toLowerCase();
  document.querySelectorAll('.ligne').forEach(el =>
    el.style.display = (!q || (el.dataset.q||'').includes(q)) ? '' : 'none');
}
charger();
</script></body></html>"""


def parse_notiflog():
    """Parse alerts.log → [{h, cam, txt}] chronologique (les messages multi-lignes
    sont regroupés)."""
    out = []
    try:
        with open(os.path.join(HOME2, "frigate", "alerts.log")) as f:
            cur = None
            for line in f:
                if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ", line):
                    if cur:
                        out.append(cur)
                    h, reste = line[:19], line[20:]
                    cam = reste[1:reste.index("]")] if "]" in reste else "?"
                    txt = reste[reste.index("]") + 1:].strip()
                    cur = {"h": h, "cam": cam, "txt": txt}
                elif cur and line.strip():
                    cur["txt"] += "\n" + line.rstrip()
            if cur:
                out.append(cur)
    except FileNotFoundError:
        pass
    return out


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        path, q = u.path, parse_qs(u.query)
        if path in ('/', '/index.html'):
            noms = sorted({p.get("nom", k) for k, p in
                           voix_intel._load().get('profils', {}).items()})
            html = PAGE.replace('@NOMS@', json.dumps(noms))
            body = html.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == '/historique':
            body = PAGE_HIST.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == '/notiflog':
            self._json(parse_notiflog())
        elif path == '/events':
            self._json(frigate_speech_events())
        elif path == '/labels':
            self._json(voix_intel._load().get('labels', {}))
        elif path == '/stats':
            self._json(voix_intel.stats())
        elif path.startswith('/labels/'):
            self._json(voix_intel._load().get('labels', {}).get(path[len('/labels/'):]))
        elif path.startswith('/audio/'):
            eid = path[len('/audio/'):]
            try:
                wp = wav_path(eid)
                if not wp:
                    return self._json({"err": "pas d'audio"}, 404)
                data = open(wp, 'rb').read()
                self.send_response(200)
                self.send_header('Content-Type', 'audio/wav')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except Exception as e:
                self._json({"err": str(e)[:120]}, 500)
        elif path.startswith('/segments/'):
            eid = path[len('/segments/'):]
            try:
                self._json([{"s": s['s'], "e": s['e'], "v": s['v']}
                            for s in segments_cached(eid)])
            except Exception as e:
                self._json({"err": str(e)[:120]}, 500)
        elif path.startswith('/transcrit/'):
            eid = path[len('/transcrit/'):]
            s, e = q.get('s', [None])[0], q.get('e', [None])[0]
            try:
                self._json({"txt": transcrire(eid, s, e)})
            except Exception as ex:
                self._json({"txt": None, "err": str(ex)[:120]}, 500)
        else:
            self._json({"err": "inconnu"}, 404)

    def do_POST(self):
        if urlparse(self.path).path != '/nom':
            return self._json({"err": "inconnu"}, 404)
        try:
            n = int(self.headers.get('Content-Length', 0))
            req = json.loads(self.rfile.read(n))
            eid, nom = str(req['id']), str(req['nom']).strip()
            if not nom:
                return self._json({"ok": False, "err": "nom vide"})
            if req.get('v') is not None:
                segs = [s for s in segments_cached(eid) if s['v'] == req['v']]
                n_emb = voix_intel.label_voice(eid, req['v'], nom, segs)
                return self._json({"ok": True, "nom": nom,
                                   "note": "" if n_emb else " (trop court, pas d'empreinte)"})
            wp = wav_path(eid)
            if not wp:
                return self._json({"ok": False, "err": "audio indisponible"})
            if nom == "__bruit__":
                voix_intel.label_event(eid, "__bruit__", wp)
                return self._json({"ok": True, "nom": "bruit"})
            ok = voix_intel.label_event(eid, nom, wp)
            return self._json({"ok": True, "nom": nom,
                               "note": "" if ok else " (audio trop court, pas d'empreinte)"})
        except Exception as e:
            return self._json({"ok": False, "err": str(e)[:120]}, 500)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"[voix-app] http://0.0.0.0:{PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
