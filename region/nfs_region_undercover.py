"""Shim: this module moved to common/tracks/region_undercover.py. The old name keeps working (same module object)."""
import pathlib as _pl
import sys as _sys

_root = str(_pl.Path(__file__).resolve().parents[1])
if _root not in _sys.path:
    _sys.path.insert(0, _root)

if __name__ == "__main__":
    import runpy
    runpy.run_module("common.tracks.region_undercover", run_name="__main__")
else:
    import common.tracks.region_undercover as _m
    _sys.modules[__name__] = _m
