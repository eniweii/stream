"""Print the streaming section table of a region file and check it against the stream file.

    python stream/modules/world/dump_sections.py TRACKS/L5RA.BUN TRACKS/STREAML5RA.BUN            # the table and a check
    python stream/modules/world/dump_sections.py TRACKS/L5RA.BUN TRACKS/STREAML5RA.BUN 2500 101   # decode these sections
    ... --all                                                                                     # decode every section
"""
import os
import pathlib as _pl
import sys
import time

_root = str(_pl.Path(__file__).resolve().parents[3])
if _root not in sys.path:
    sys.path.insert(0, _root)

from common.gfx import world_data  # noqa: E402
from common.tracks import streaming  # noqa: E402


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    with open(argv[0], "rb") as f:
        table = streaming.read_table(f.read())
    size = os.path.getsize(argv[1])
    end = max((e.offset + e.size for e in table.values()), default=0)
    print("%d sections, table ends at %d, stream file is %d bytes" % (len(table), end, size))
    bad = [n for n, e in table.items() if e.offset + e.size > size]
    print("sections past the end of the file: %d" % len(bad))
    numbers = [int(a) for a in argv[2:] if a.isdigit()]
    if "--all" in argv:
        numbers = sorted(table)
    if not numbers:
        for n in sorted(table):
            e = table[n]
            print("%5d %-6s offset %11d size %9d perm %9d" % (n, e.name, e.offset, e.size, e.perm_size))
        return 0
    failed = 0
    with open(argv[1], "rb") as f:
        for n in numbers:
            t0 = time.time()
            try:
                s = world_data.decode(n, streaming.read_section(f, table[n]))
            except Exception as exc:
                print("%5d FAILED %s: %s" % (n, type(exc).__name__, exc))
                failed += 1
                continue
            print("%5d %9d bytes: %5d solids, %4d textures, %6d instances, %.2f s%s" % (
                n, table[n].size, len(s.meshes), len(s.textures), len(s.info_index), time.time() - t0,
                ("  notes: " + "; ".join(s.notes[:3])) if s.notes else ""))
    print("%d sections decoded, %d failed" % (len(numbers) - failed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
