#!/usr/bin/env python3
"""Sert un flux MJPEG local depuis des caméras Reolink batterie (snapshots API CGI).
Usage: python3 battery-mjpeg.py [--port 8777] [--interval 10] [suffixes...]
Ex: python3 battery-mjpeg.py --interval 10 147
Les identifiants viennent de /home/cyril/frigate/.env (FRIGATE_RTSP_*).
URL de sortie: http://<host>:<port>/stream  (et /last_<suffix>.jpg)
"""
import argparse
import http.server
import os
import socketserver
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from battery_snap import BatteryCam, load_creds

latest = {}          # suffix -> (jpeg bytes, ts, model, name)
lock = threading.Lock()


def poller(suffix, interval):
    ip = f"192.168.0.{suffix}"
    user, pw = load_creds()
    while True:
        try:
            cam = getattr(poller, f"cam_{suffix}", None)
            if cam is None:
                cam = BatteryCam(ip, user, pw)
                info = cam.cmd("GetDevInfo").get("value", {}).get("DevInfo", {})
                print(f"[{suffix}] {info.get('model')} «{info.get('name')}» connectée", flush=True)
                setattr(poller, f"cam_{suffix}", cam)
            jpg = cam.snap()
            if jpg:
                with lock:
                    latest[suffix] = (jpg, time.time())
        except Exception as e:
            print(f"[{suffix}] err: {e}", flush=True)
            setattr(poller, f"cam_{suffix}", None)   # re-login au prochain tour
            time.sleep(min(interval * 3, 60))
            continue
        time.sleep(interval)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/stream":
            with lock:
                suffix = next(iter(latest), None)
            if not suffix:
                self.send_error(503, "aucune caméra connectée")
                return
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                while True:
                    with lock:
                        item = latest.get(suffix)
                    if item:
                        jpg, _ = item
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n")
                        self.wfile.write(jpg)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                    time.sleep(0.5)
            except (BrokenPipeError, ConnectionResetError):
                pass
        elif self.path.startswith("/last_"):
            suffix = self.path.split("_")[1].split(".")[0]
            with lock:
                item = latest.get(suffix)
            if not item:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.end_headers()
            self.wfile.write(item[0])
        else:
            self.send_error(404)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("suffixes", nargs="+", help="derniers octets des IP (ex: 147)")
    ap.add_argument("--port", type=int, default=8777)
    ap.add_argument("--interval", type=float, default=10.0)
    args = ap.parse_args()

    for s in args.suffixes:
        threading.Thread(target=poller, args=(s, args.interval), daemon=True).start()
    time.sleep(3)

    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("0.0.0.0", args.port), Handler) as httpd:
        print(f"MJPEG serveur sur :{args.port} pour {args.suffixes} (intervalle {args.interval}s)", flush=True)
        httpd.serve_forever()
