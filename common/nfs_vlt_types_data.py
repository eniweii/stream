"""Shim: this module moved to common/vlt/types_data.py. The old name keeps working (same module object)."""
import pathlib as _pl
import sys as _sys

_root = str(_pl.Path(__file__).resolve().parents[1])
if _root not in _sys.path:
    _sys.path.insert(0, _root)
import common.vlt.types_data as _m

if __name__ == "__main__":
    pass
else:
    _sys.modules[__name__] = _m
