import json, urllib.request
s = json.load(urllib.request.urlopen("http://127.0.0.1:5000/api/stats", timeout=10))
for cam, c in sorted(s.get("cameras", {}).items()):
    print(f"{cam}: camera_fps={c.get('camera_fps',0):.1f} detect={c.get('detection_fps',0):.1f} "
          f"process={c.get('process_fps',0):.1f} skipped={c.get('skipped_fps')}")
d = s.get("detectors", {})
print("detectors:", {k: round(v.get("inference_speed", 0), 1) for k, v in d.items()})
