#!/usr/bin/env python3
"""The event icon table of an exe, without the attribute bins: find_icon_table.py NFSC.exe (the product tool is stream/modules/races/exe_icon_table.py)."""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "common"), str(ROOT / "stream/modules/races")]
import exe_icon_table  # noqa: E402

if len(sys.argv) != 2:
    raise SystemExit(__doc__)
for row in exe_icon_table.scan(pathlib.Path(sys.argv[1]).read_bytes(), None, print):
    print(row[0], row[3])
