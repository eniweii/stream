"""Check the effect layers of the streamed world against your game: definitions, textures, and what the sections hold.

    python stream/modules/world/dump_effects.py "C:/.../Need for Speed Carbon" 101 111 723      # these sections
    python stream/modules/world/dump_effects.py "C:/.../Need for Speed Carbon"                  # every section (slow)
"""
import os
import pathlib as _pl
import sys
from collections import Counter

_root = str(_pl.Path(__file__).resolve().parents[3])
if _root not in sys.path:
    sys.path.insert(0, _root)

from common.gfx import world_effects as fx  # noqa: E402
from common.tracks import effects, streaming  # noqa: E402


def main(argv):
    if not argv:
        print(__doc__)
        return 1
    from common.game.folder import GameFolder
    from common.vlt import reader
    root = argv[0]
    folder = GameFolder(root, "CARBON")
    with open(folder.path("tracks/L5RA.BUN"), "rb") as f:
        table = streaming.read_table(f.read())
    defs = fx.Definitions(reader.load_game(root, "CARBON"))
    textures = fx.global_textures(root)
    print("GLOBAL/GLOBALB textures: %d" % len(textures))
    for name in fx.FLARE_TEXTURES:
        print("  flare texture %-20s %s" % (name, "found" if fx.bin_hash(name) in textures else "MISSING"))
    for type_ in (13, 14, 15, 16, 17, 18, 22):
        layers = defs.flare(type_)
        print("  flare type %2d: %s" % (type_, "; ".join("colour %s size %g..%g" % (
            tuple(round(float(v), 2) for v in x["colour"]), x["min_size"], x["max_size"]) for x in layers) or "NOT FOUND"))

    numbers = [int(a) for a in argv[1:]] or sorted(table)
    groups, types, lights, markers = Counter(), Counter(), 0, 0
    with open(folder.path("tracks/STREAML5RA.BUN"), "rb") as f:
        for n in numbers:
            if n not in table:
                print("section %d is not in the table" % n)
                continue
            data = streaming.read_section(f, table[n])
            groups.update(g for g, _p, _r in effects.triggers(data))
            for rows in effects.markers(data).values():
                types.update(t for _p, t, _c in rows)
                markers += len(rows)
            lights += len(effects.lights(data))
    print("%d sections: %d emitter placements, %d flare markers on models, %d light-pack lights" % (
        len(numbers), sum(groups.values()), markers, lights))
    print("flare marker types: %s" % dict(sorted(types.items())))
    wanted = Counter()
    for group, count in groups.most_common():
        layers = defs.layers(group)
        print("  group 0x%08X x%-4d %s" % (group, count, "%d layers" % len(layers) if layers else "NOT FOUND"))
        for layer in layers:
            tex = layer.get("texture") or {}
            key = tex.get("mEnum") if isinstance(tex, dict) else None
            wanted["found" if key in textures else "not in GLOBALB (%r)" % key] += 1
    print("particle textures: %s" % dict(wanted))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
