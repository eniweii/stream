#!/usr/bin/env python3
"""Which name is a 32 bit key? hash_probe.py 713373265 FX_MARKER_RING_TFK ... (names default to the known GLOBALB solids and icon groups)."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))
from common.hash.hashing import bin_hash, vlt_hash  # noqa: E402

KNOWN = ["FX_MARKER_RING_" + c for c in "YELLOW TFK LAVENDER FUSHIA GREEN WHITE ORANGE".split()] + ["DEBRIS_GEOMETRY_FLARERING_00"] + \
    ["fxgame_icongrp_" + c for c in "sprint circuit drift drag lapk tollb speedt rivalr safe lot chop hidecar".split()] + ["fxgame_speedcam"]

if len(sys.argv) < 2:
    raise SystemExit(__doc__)
key = int(sys.argv[1], 0)
for name in sys.argv[2:] or KNOWN:
    for prefix in ("", "EmittedGeo_"):
        for text in (prefix + name, (prefix + name).lower(), (prefix + name).upper()):
            for f in (bin_hash, vlt_hash):
                if f(text) == key:
                    print("%s(%r) = 0x%08x" % (f.__name__, text, key))
