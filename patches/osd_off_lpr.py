#!/usr/bin/env python3
"""Coupe l'OSD horodatage sur toutes les caméras (pollution LPR), garde le nom sur les grands angles.
Zoom channels (canal 1 de .104 et .147) : nom coupé aussi (detect-only, pas d'enregistrement).
Secrets lus dans ~/frigate/.env, jamais affichés."""
import json, os, urllib.request, ssl, base64

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

env = {}
for line in open(os.path.expanduser('~/frigate/.env')):
    if '=' in line and not line.strip().startswith('#'):
        k, v = line.strip().split('=', 1)
        env[k] = v
USER, PWD = env['FRIGATE_RTSP_USER'], env['FRIGATE_RTSP_PASSWORD']

# cam: ip -> {channel: disable_name}
CAMS = {
    '192.168.0.104': {0: False, 1: True},   # .104_zoom = canal 1 (detect only)
    '192.168.0.106': {0: False},            # monobloc
    '192.168.0.147': {0: False, 1: True},   # .147_zoom = canal 1 (detect only)
    '192.168.0.150': {0: False, 1: False},  # canal 1 existe ? on tente, nom gardé
}

def call(ip, params, body=None, timeout=15):
    url = f"https://{ip}/api.cgi?{params}&user={USER}&password={PWD}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        return json.loads(r.read().decode())

for ip, chans in CAMS.items():
    for ch, disable_name in chans.items():
        try:
            rsp = call(ip, f"cmd=GetOsd", [{"cmd": "GetOsd", "action": 1, "param": {"channel": ch}}])
            item = rsp[0]
            if item.get('code') != 0:
                # canal inexistant (ex: canal 1 d'une monobloc)
                print(f"{ip} ch{ch}: pas de canal ({item.get('error', {}).get('detail', 'n/a')})")
                continue
            osd = item['value']['Osd'] if 'value' in item else item['initial']['Osd']
            osd['channel'] = ch
            osd['osdTime']['enable'] = 0
            if disable_name:
                osd['osdChannel']['enable'] = 0
            rsp2 = call(ip, f"cmd=SetOsd", [{"cmd": "SetOsd", "action": 1, "param": {"Osd": osd}}])
            ok = rsp2[0].get('code') == 0
            print(f"{ip} ch{ch}: osdTime OFF, name {'OFF' if disable_name else 'gardé'} → {'OK' if ok else rsp2[0]}")
        except Exception as e:
            print(f"{ip} ch{ch}: ERREUR {e}")
