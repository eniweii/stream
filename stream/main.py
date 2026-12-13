"""Stream: one window for all stream tools. Pick the Game and the Game folder, then pick a tool.

    python stream/main.py
"""
import pathlib as _pl
import sys as _sys

_root = _pl.Path(__file__).resolve().parents[1]
for _p in (_root, _root / "stream" / "modules" / "launcher"):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

if __name__ == "__main__":
    import stream_app
    stream_app.run()
