"""Shim: this module moved to stream/modules/races/race_scan.py. The old name keeps working (same module object)."""
import pathlib as _pl
import sys as _sys

_root = str(_pl.Path(__file__).resolve().parents[1])
if _root not in _sys.path:
    _sys.path.insert(0, _root)

if __name__ == "__main__":
    import runpy
    runpy.run_module("stream.modules.races.race_scan", run_name="__main__")
else:
    import stream.modules.races.race_scan as _m
    _sys.modules[__name__] = _m
