"""Puts the repo root and every folder with flat-named modules on sys.path (tests run as scripts or by discovery)."""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
_DIRS = ['common', 'region', 'scenery', 'solids_materials', 'gameplay', 'stream/modules/emitters', 'stream/modules/flares', 'stream/modules/lights', 'stream/modules/materials', 'stream/modules/probes', 'stream/modules/races', 'stream/modules/roads', 'stream/modules/sections', 'stream/modules/texture_anim', 'stream/modules/viewers', 'stream/modules/world_anim', 'stream/modules/zones']
_DIRS += ["viewers", "beamng", "beamng/flares", "beamng/lights", "beamng/particles", "beamng/races"]
for _d in reversed([""] + _DIRS):
    _p = str(ROOT / _d) if _d else str(ROOT)
    if _p not in sys.path:
        sys.path.insert(0, _p)
