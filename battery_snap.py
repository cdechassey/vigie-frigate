#!/usr/bin/env python3
"""Snapshot des caméras Reolink batterie via l'API CGI Digest/AES.
Usage: python3 battery-snap.py [IP] [SORTIE.jpg]
Défaut: 192.168.0.147 -> stdout info + fichier.
Le mot de passe est lu dans /home/cyril/frigate/.env (FRIGATE_RTSP_PASSWORD).
"""
import base64
import hashlib
import json
import pathlib
import random
import ssl
import sys
import urllib.error
import urllib.request

try:
    from cryptography.hazmat.decrepit.ciphers.modes import CFB
except ImportError:
    from cryptography.hazmat.primitives.ciphers.modes import CFB
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

IV = b"bcswebapp1234567"
ENV = pathlib.Path("/home/cyril/frigate/.env")
ctx = ssl._create_unverified_context()


def load_creds():
    user, pw = "admin", ""
    for line in ENV.read_text().splitlines():
        if line.startswith("FRIGATE_RTSP_USER="):
            user = line.split("=", 1)[1]
        elif line.startswith("FRIGATE_RTSP_PASSWORD="):
            pw = line.split("=", 1)[1]
    return user, pw


def aes_dec(key, data):
    dec = Cipher(algorithms.AES(key), CFB(IV)).decryptor()
    return (dec.update(data) + dec.finalize()).rstrip(b"\x00")


def aes_enc(key, data):
    enc = Cipher(algorithms.AES(key), CFB(IV)).encryptor()
    return base64.b64encode(enc.update(data) + enc.finalize()).decode()


def post(ip, url, body, timeout=30):
    req = urllib.request.Request(f"https://{ip}/{url}",
                                 data=body.encode() if isinstance(body, str) else body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.read(), dict(e.headers)


class BatteryCam:
    def __init__(self, ip, user, password):
        self.ip, self.user, self.password = ip, user, password
        self._login()

    def _login(self):
        _, h = post(self.ip, "cgi-bin/api.cgi?cmd=Login",
                          json.dumps([{"cmd": "Login", "action": 0, "param": {"Version": 1}}]))
        wa = h.get("WWW-Authenticate") or h.get("www-authenticate")
        if not wa:
            raise RuntimeError("pas de challenge Digest")
        vals = dict(p.strip().split("=", 1) for p in wa.replace("Digest", "").split(",") if "=" in p)
        g = lambda k: vals.get(k, "").strip().strip('"')
        realm, qop, nonce, nc = g("realm"), g("qop"), g("nonce"), g("nc")
        uri = "cgi-bin/api.cgi?cmd=Login"
        self.cnonce = hashlib.md5(str(random.random()).encode()).hexdigest()[:16].ljust(48, "0")[:48]
        ha1 = hashlib.md5(f"{self.user}:{realm}:{self.password}".encode()).hexdigest()
        ha2 = hashlib.md5(f"POST:{uri}".encode()).hexdigest()
        response = hashlib.md5(f"{ha1}:{nonce}:{nc}:{self.cnonce}:{qop}:{ha2}".encode()).hexdigest()
        self.aes_key = hashlib.md5(
            f"{nonce}-{self.password}-{self.cnonce}".encode()).hexdigest()[:16].upper().encode()
        body = [{"cmd": "Login", "action": 0,
                 "param": {"Version": 1,
                           "Digest": {"UserName": self.user, "Realm": realm, "Method": "POST",
                                      "Uri": uri, "Nonce": nonce, "Nc": nc, "Cnonce": self.cnonce,
                                      "Qop": qop, "Response": response}}}]
        resp, _ = post(self.ip, "cgi-bin/api.cgi?cmd=Login", json.dumps(body))
        try:
            data = json.loads(resp)
        except Exception:
            data = json.loads(aes_dec(self.aes_key, base64.b64decode(resp)))
        r0 = data[0]
        if r0.get("code") != 0:
            raise RuntimeError(f"login refusé: {r0.get('error')}")
        tok = r0["value"]["Token"]
        self.token = tok["name"]
        self.counts = [{"id": w, "val": tok.get("checkBasic", 0), "free": True}
                       for w in range(tok.get("countTotal", 32))]

    def cmd(self, cmd, param=None):
        c = random.choice([x for x in self.counts if x["free"] and x["id"] not in (0, 1, 2)])
        c["val"] += 1
        query = "encrypt=" + aes_enc(self.aes_key, f"countId={c['id']}&checkNum={c['val']}&cmd={cmd}".encode())
        payload = aes_enc(self.aes_key,
                          json.dumps([{"cmd": cmd, "action": 0, "param": param or {}}]).encode())
        resp, _ = post(self.ip, f"cgi-bin/api.cgi?token={self.token}&{query}", payload)
        c["free"] = True
        return json.loads(aes_dec(self.aes_key, base64.b64decode(resp)))[0]

    def snap(self):
        c = random.choice([x for x in self.counts if x["free"] and x["id"] not in (0, 1, 2)])
        c["val"] += 1
        query = "encrypt=" + aes_enc(self.aes_key, f"countId={c['id']}&checkNum={c['val']}&cmd=Snap".encode())
        payload = aes_enc(self.aes_key,
                          json.dumps([{"cmd": "Snap", "action": 0, "param": {"channel": 0}}]).encode())
        resp, _ = post(self.ip, f"cgi-bin/api.cgi?token={self.token}&{query}", payload)
        c["free"] = True
        if resp[:3] == b"\xff\xd8\xff":
            return resp
        dec = aes_dec(self.aes_key, base64.b64decode(resp))
        return dec if dec[:3] == b"\xff\xd8\xff" else None


if __name__ == "__main__":
    ip = sys.argv[1] if len(sys.argv) > 1 else "192.168.0.147"
    out = sys.argv[2] if len(sys.argv) > 2 else f"/home/cyril/.hermes/cache/scratch/cam-{ip.split('.')[-1]}.jpg"
    user, pw = load_creds()
    cam = BatteryCam(ip, user, pw)
    info = cam.cmd("GetDevInfo")
    d = info.get("value", {}).get("DevInfo", {})
    print(f"{ip}: {d.get('model')} « {d.get('name')} » fw {d.get('firmVer')}")
    jpg = cam.snap()
    if jpg:
        pathlib.Path(out).write_bytes(jpg)
        print(f"snapshot {len(jpg)} octets -> {out}")
    else:
        print("snapshot indisponible")
