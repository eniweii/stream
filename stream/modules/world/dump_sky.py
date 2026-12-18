#!/usr/bin/env python3
"""What the game has for the sky: the textures of GLOBAL with SKY in their name, and the vault fields that mention it.

    python stream/modules/world/dump_sky.py <game folder>
"""
# stream bootstrap: make the shared library folders importable
import pathlib as _pl, sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[3]))

from common.gfx import world_env
from common.vlt import reader


def main():
    if len(_sys.argv) != 2:
        raise SystemExit(__doc__)
    root = _sys.argv[1]
    print("Textures (name, key, size, file below GLOBAL):")
    for name, (key, d, where) in sorted(world_env.scan(root).items()):
        print("  %-32s 0x%08X %4dx%-4d %s%s" % (name, key, d["w"], d["h"], where, "  cube" if "faces" in d else ""))
    print("Vault (class, collection, field = value):")
    for row in reader.load_game(root, "CARBON").rows:
        for field, value in row.items(inherited=False):
            text = str(reader._plain(value))
            if "SKY" in str(field).upper() or "SKY_" in text.upper():
                print("  %s %s %s = %s" % (reader.key_name(row.cls.key), row.name, field, text[:160]))


if __name__ == "__main__":
    main()
