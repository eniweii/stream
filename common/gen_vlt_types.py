"""Shim: this module moved to common/vlt/gen_types.py. The old name keeps working (same module object)."""
import pathlib as _pl
import sys as _sys

_root = str(_pl.Path(__file__).resolve().parents[1])
if _root not in _sys.path:
    _sys.path.insert(0, _root)
import common.vlt.gen_types as _m

if __name__ == "__main__":
    _m.main()
else:
    _sys.modules[__name__] = _m
