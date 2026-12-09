#!/usr/bin/env python3
"""Vérification OSD sur toutes les caméras/canaux + retry si besoin."""
import json, os, time, urllib.request, ssl

ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
env = {}
for line in open(os.path.expanduser('~/frigate/.env')):
    if '=' in line and not line.strip().startswith('#'):
        k, v = line.strip().split('=', 1); env[k] = v
USER, PWD = env['FRIGATE_RTSP_USER'], env['FRIGATE_RTSP_PASSWORD']
CAMS = {'192.168.0.104': [0, 1], '192.168.0.106': [0], '192.168.0.147': [0, 1], '192.168.0.150': [0]}

def call(ip, params, body=None, tries=3):
    url = f"https://{ip}/api.cgi?{params}&user={USER}&password={PWD}"
    data = json.dumps(body).encode() if body is not None else None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            if i == tries - 1: raise
            time.sleep(2)

for ip, chans in CAMS.items():
    for ch in chans:
        rsp = call(ip, "cmd=GetOsd", [{"cmd": "GetOsd", "action": 1, "param": {"channel": ch}}])
        item = rsp[0]
        if item.get('code') != 0:
            print(f"{ip} ch{ch}: {item.get('error', {}).get('detail')}")
            continue
        osd = item.get('value', {}).get('Osd') or item.get('initial', {}).get('Osd')
        t, c = osd['osdTime']['enable'], osd['osdChannel']['enable']
        if t:  # retry fix
            osd['channel'] = ch; osd['osdTime']['enable'] = 0
            rsp2 = call(ip, "cmd=SetOsd", [{"cmd": "SetOsd", "action": 1, "param": {"Osd": osd}}])
            ok = rsp2[0].get('code') == 0
            print(f"{ip} ch{ch}: RETRY osdTime OFF → {'OK' if ok else 'FAIL ' + json.dumps(rsp2[0])}")
        else:
            print(f"{ip} ch{ch}: osdTime=0 ✅ name={'ON' if c else 'off'} ({osd['osdChannel'].get('name','')!r})")
