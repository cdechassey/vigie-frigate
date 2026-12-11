#!/usr/bin/python3
"""frigate-whisperd : daemon résident de transcription whisper.

Le pipeline précédent (transcribe_speech) lançait un `docker exec` qui
rechargeait faster-whisper large-v3 à CHAQUE appel (~15-20 s de chargement
avant même de transcrire). Ici le modèle est chargé une fois pour toutes :
les transcriptions passent de 30-60 s à ~2-5 s.

API : POST http://127.0.0.1:8124/transcribe  {"wav": "/chemin/absolu.wav"}
      → {"text": "..."} (ou {"error": "..."})
Optionnel : {"language": "fr"} (défaut fr), {"beam": 1}
"""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL_DIR = "/home/cyril/frigate/config/model_cache"
PORT = 8124
_semaphore = threading.Semaphore(2)  # 2 transcriptions concurrentes max (CPU)

_model = None
_model_lock = threading.Lock()


def get_model():
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                from faster_whisper import WhisperModel
                _model = WhisperModel("large-v3", device="cpu",
                                      compute_type="int8", download_root=MODEL_DIR)
    return _model


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence : journald suffit
        pass

    def do_POST(self):
        if self.path != "/transcribe":
            self._reply(404, {"error": "route inconnue"})
            return
        try:
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        except Exception:
            self._reply(400, {"error": "json invalide"})
            return
        wav = req.get("wav", "")
        if not (wav.startswith("/") and os.path.isfile(wav)):
            self._reply(400, {"error": "wav introuvable"})
            return
        lang = req.get("language", "fr")
        beam = int(req.get("beam", 1))
        try:
            with _semaphore:
                m = get_model()
                segs, info = m.transcribe(wav, language=lang, beam_size=beam,
                                          vad_filter=True)
                text = " ".join(s.text for s in segs).strip()
            self._reply(200, {"text": text,
                              "lang": getattr(info, "language", lang)})
        except Exception as e:
            self._reply(500, {"error": str(e)[:200]})

    def do_GET(self):
        self._reply(200, {"ok": True, "model": "large-v3 int8"})

    def _reply(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    print("[whisperd] chargement du modèle…", flush=True)
    get_model()
    print("[whisperd] prêt", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
