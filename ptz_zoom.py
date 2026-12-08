#!/usr/bin/python3
"""ptz_zoom.py — zoom motorisé sur une caméra Reolink filaire (login plain legacy).

CLI:
  ptz_zoom.py <ip> get                # position zoom actuelle (canal 0)
  ptz_zoom.py <ip> zoom <pos>         # positionner le zoom (0-8000)
  ptz_zoom.py <ip> zoom-to <pos> [restore_s]   # zoom + retour à la position d'origine

Le mot de passe vient de ~/frigate/.env (jamais en clair)."""
import json, os, ssl, sys, time, urllib.request

ENV_FILE = os.path.expanduser("~/frigate/.env")
ssl._create_default_https_context = ssl._create_unverified_context


def creds():
    env = {}
    for line in open(ENV_FILE):
        line = line.strip()
        if line.startswith("FRIGATE_RTSP_") and "=" in line:
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip()
    return env.get("FRIGATE_RTSP_USER", "admin"), env.get("FRIGATE_RTSP_PASSWORD", "")


def client(ip):
    user, password = creds()
    body = json.dumps([{"cmd": "Login", "action": 0,
                        "param": {"User": {"userName": user, "password": password}}}]).encode()
    req = urllib.request.Request(f"https://{ip}/cgi-bin/api.cgi?cmd=Login",
                                 data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        d = json.loads(r.read())
    token = d[0]["value"]["Token"]["name"]
    return token, user


def cmd(ip, token, name, param=None):
    payload = [{"cmd": name, "action": 1, "token": token}]
    if param is not None:
        payload[0]["param"] = param
    data = json.dumps(payload).encode()
    req = urllib.request.Request(f"https://{ip}/cgi-bin/api.cgi?cmd={name}&token={token}",
                                 data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def get_zoom(ip, token):
    d = cmd(ip, token, "GetZoomFocus", {"channel": 0})
    v = d[0]["value"]["ZoomFocus"]["zoom"]["pos"]
    return int(v)


def set_zoom(ip, token, pos):
    return cmd(ip, token, "SetZoomFocus",
               {"channel": 0, "zoom": {"pos": int(pos)}})


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    ip, action = sys.argv[1], sys.argv[2]
    token, user = client(ip)
    if action == "get":
        print(get_zoom(ip, token))
    elif action == "zoom":
        set_zoom(ip, token, int(sys.argv[3]))
        print("zoom →", sys.argv[3])
    elif action == "zoom-to":
        orig = get_zoom(ip, token)
        set_zoom(ip, token, int(sys.argv[3]))
        print("zoom", orig, "→", sys.argv[3])
        if len(sys.argv) > 4:
            time.sleep(int(sys.argv[4]))
            set_zoom(ip, token, orig)
            print("retour →", orig)
    else:
        print(__doc__)
        sys.exit(1)
