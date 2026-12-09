#!/usr/bin/env python3
"""Interface d'étiquetage des voix — http://192.168.0.190:8890

Liste les events speech de Frigate, propose l'audio à écouter, et l'utilisateur
nomme le locuteur. Chaque attribution consolide un profil d'empreinte vocale
(voix_intel.py) utilisé ensuite par frigate-alerts.py pour identifier les voix.
"""
import json
import os
import subprocess
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import voix_intel

PORT = 8890
FRIGATE_API = "http://127.0.0.1:5000"
WAV_DIR = "/home/cyril/frigate/media/voix"
envd = {}
for line in open('/home/cyril/frigate/.env'):
    if '=' in line and not line.strip().startswith('#'):
        k, v = line.strip().split('=', 1); envd[k.strip()] = v.strip()
API_KEY = envd.get('FRIGATE_API_KEY', envd.get('API_KEY', ''))

os.makedirs(WAV_DIR, exist_ok=True)

PAGE = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<title>Étiquetage des voix — Vigie</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:system-ui,sans-serif;max-width:860px;margin:0 auto;padding:16px;background:#111;color:#eee}
h1{font-size:1.3em} h2{font-size:1.05em;margin-top:28px;color:#9cf}
.card{background:#1c1c1e;border-radius:10px;padding:12px 14px;margin:10px 0}
.meta{color:#aaa;font-size:.85em}
audio{width:100%;margin:8px 0}
input{padding:7px 10px;border-radius:6px;border:1px solid #444;background:#2a2a2c;color:#eee;font-size:1em}
button{padding:7px 14px;border-radius:6px;border:0;background:#2f6fed;color:#fff;cursor:pointer;font-size:1em}
button.gris{background:#555}
.trans{margin-top:6px;font-style:italic;color:#ccc;display:none}
.stats{display:flex;gap:10px;flex-wrap:wrap}
.stat{background:#1c1c1e;border-radius:8px;padding:8px 14px;font-size:.9em}
.vide{color:#888;font-style:italic}
.ok{color:#6f6;font-weight:bold}
</style></head><body>
<h1>🎙️ Étiquetage des voix</h1>
<p class="meta">Écoute un extrait, dis qui parle, enregistre. Chaque nom consolide le profil
utilisé par les alertes pour identifier les voix. Les extraits non intelligibles → « Bruit/artefact ».</p>
<h2>Profils</h2><div class="stats" id="stats"></div>
<h2>À nommer</h2><div id="liste"><span class="vide">chargement…</span></div>
<script>
const NOMS = @NOMS@;
async function charger(){
  const evs = await (await fetch('/events')).json();
  const lab = await (await fetch('/labels')).json();
  const stats = await (await fetch('/stats')).json();
  document.getElementById('stats').innerHTML = Object.keys(stats).length
    ? Object.entries(stats).map(([n,s])=>`<div class="stat"><b>${n}</b> — ${s.n} extrait(s), maj ${s.maj}</div>`).join('')
    : '<span class="vide">aucun profil — commence par nommer un extrait</span>';
  const restants = evs.filter(e => !lab[e.id]);
  document.getElementById('liste').innerHTML = restants.length ? restants.map(e =>
    `<div class="card" id="c${e.id}">
      <div class="meta">${e.h} — ${e.cam_nom} — score ${e.score}%</div>
      <audio controls preload="none" src="/audio/${e.id}"></audio>
      <div><button class="gris" onclick="transcrire('${e.id}')">💬 Transcrire</button>
      <div class="trans" id="t${e.id}"></div></div>
      <div style="margin-top:8px">
        <input list="noms" id="n${e.id}" placeholder="Qui parle ? ex: Cyril" style="width:220px">
        <button onclick="nommer('${e.id}')">Enregistrer</button>
        <button class="gris" onclick="nommer('${e.id}','__bruit__')">Bruit/artefact</button>
      </div></div>`).join('')
    : '<span class="vide">tout est étiqueté — les nouveaux events speech apparaîtront ici</span>';
  const dl = document.createElement('datalist'); dl.id='noms';
  dl.innerHTML = NOMS.map(n=>`<option value="${n}">`).join('');
  document.body.appendChild(dl);
}
async function transcrire(id){
  const el = document.getElementById('t'+id); el.style.display='block'; el.textContent='transcription en cours…';
  const r = await (await fetch('/transcrit/'+id)).json();
  el.textContent = r.txt ? '« ' + r.txt + ' »' : '(aucune parole intelligible)';
}
async function nommer(id, bruit){
  const nom = bruit || document.getElementById('n'+id).value.trim();
  if(!nom){ alert('entre un nom'); return; }
  const r = await (await fetch('/nom', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({id, nom})})).json();
  if(r.ok){ document.getElementById('c'+id).style.opacity=.4;
    document.getElementById('c'+id).insertAdjacentHTML('beforeend','<div class="ok">✓ '+nom+'</div>');
    charger(); }
  else alert('erreur : '+r.err);
}
charger(); setInterval(()=>{ if(!document.querySelector('audio[controls]:hover')) charger(); }, 60000);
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
        out.append({"id": e['id'],
                    "h": time.strftime('%d/%m %H:%M', time.localtime(e['start_time'])),
                    "cam": e['camera'],
                    "cam_nom": (lieux.get(e['camera'], {}) or {}).get('nom', e['camera']),
                    "score": int((e.get('data') or {}).get('score', 0) * 100)})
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


def transcrire(event_id):
    """Whisper large-v3 dans le conteneur (avec cache disque)."""
    cache = os.path.join(WAV_DIR, event_id.replace('/', '_') + ".txt")
    if os.path.exists(cache):
        return open(cache).read().strip()
    wp = wav_path(event_id)
    if not wp:
        return None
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
    with open(wp, 'rb') as f:
        r = subprocess.run(["docker", "exec", "-i", "frigate", "python3", "-c", code],
                           stdin=f, capture_output=True, text=True, timeout=180)
    txt = (r.stdout or "").strip()
    if txt:
        open(cache, 'w').write(txt)
    return txt or None


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ('/', '/index.html'):
            html = PAGE.replace('@NOMS@', json.dumps(sorted(voix_intel._load().get('profils', {}).keys())))
            body = html.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == '/events':
            self._json(frigate_speech_events())
        elif path == '/labels':
            self._json(voix_intel._load().get('labels', {}))
        elif path == '/stats':
            self._json(voix_intel.stats())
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
        elif path.startswith('/transcrit/'):
            eid = path[len('/transcrit/'):]
            try:
                self._json({"txt": transcrire(eid)})
            except Exception as e:
                self._json({"txt": None, "err": str(e)[:120]}, 500)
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
