"""frigate_alerts_helpers.py — constantes partagées entre les scripts du système."""
import os
import yaml

LIEUX_FILE = os.path.expanduser("~/frigate/lieux.yml")

# Caméras Frigate (synchronisées avec config.yml)
CAMS = ["cam_104", "cam_104_zoom", "cam_150", "cam_106", "cam_147", "cam_147_zoom"]


def cam_names():
    """{cam_id: nom lisible} depuis lieux.yml, repli sur l'id brut."""
    try:
        lieux = yaml.safe_load(open(LIEUX_FILE))
        return {c: (v.get("nom") or c) for c, v in (lieux.get("cameras") or {}).items()}
    except Exception:
        return {c: c for c in CAMS}
