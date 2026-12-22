#!/usr/bin/env python3
"""
exe_icon_table.py - the table of the game's event icons (GIcon kEffectInfo in the exe): which particle effect group each icon type shows.

The game builds an event marker from a table that is code, not data: one record per icon type of three 32 bit words (type, model hash,
particle hash). The particle hash is the key of an emitter group of the attribute bins, the marker the game draws is that whole group
(the icon, the star and the ground streak are layers of it). This tool finds the table in the exe (by its layout: types 1, 2, 3 ...
in records of 12 bytes), names every group with the game's attribute bins and lists the emitters in it.

Usage:
    python stream/modules/races/exe_icon_table.py <game folder>                (finds NFSC.exe or speed.exe in it)
    python stream/modules/races/exe_icon_table.py <game folder> --exe C:/x/NFSC.exe
Default output: outputs/exe_icon_table/exe_icon_table.tsv  (index, type, model hash, particle hash, group name, emitters in the group)
"""
# stream bootstrap: make the shared library folders importable
import pathlib as _pl, sys as _sys
_sys.path[:0] = [str(_pl.Path(__file__).resolve().parents[3])] + [str(_pl.Path(__file__).resolve().parents[3] / _d) for _d in ['common', 'region', 'scenery', 'solids_materials', 'gameplay', 'stream/modules/emitters', 'stream/modules/flares', 'stream/modules/lights', 'stream/modules/materials', 'stream/modules/probes', 'stream/modules/races', 'stream/modules/roads', 'stream/modules/sections', 'stream/modules/texture_anim', 'stream/modules/viewers', 'stream/modules/world_anim', 'stream/modules/zones']]

import argparse
import os
import struct

from nfs_outputs import out_dir

RECORD = 12
RECORDS = 17                # types 1 .. 17 in the Carbon exe (the decomp's enum for Most Wanted has 16 and an invalid 0)
NEEDED = 8                  # the first records that must count up to accept a table
EXE_NAMES = ("NFSC.exe", "speed.exe", "Speed.exe")


def find_tables(data):
    """File offsets of every run of records whose type words count 1, 2, 3 ... (a table candidate)."""
    out = []
    for o in range(0, len(data) - RECORD * RECORDS, 4):
        if all(struct.unpack_from("<I", data, o + RECORD * k)[0] == k + 1 for k in range(NEEDED)):
            out.append(o)
    return out


def read_table(data, offset):
    return [struct.unpack_from("<III", data, offset + RECORD * k) for k in range(RECORDS)]


def looks_like_icons(records):
    """The icon table has no model hashes and a hash (a large number) for most records; other runs of counting words are offsets or sizes."""
    hashes = [p for _t, _m, p in records if p > 0x10000]
    return sum(1 for _t, m, _p in records if m == 0) >= RECORDS - 2 and len(hashes) >= 8 and len(set(hashes)) >= 6


def group_info(db, key):
    """(group name or 0xHASH, [emitter names]) of an emitter group key; ('', []) when the bins do not have it."""
    if db is None or not key:
        return "", []
    row = db.find("emittergroup", key)
    if row is None:
        return "", []
    from common.gfx import world_effects
    from common.vlt.reader import key_name
    emitters = world_effects._fields(row).get("emitters") or {}
    out = []
    for e in (emitters.get("Data", []) if isinstance(emitters, dict) else emitters):
        k = e.get("CollectionKey") if isinstance(e, dict) else None
        if isinstance(k, str) and k.lower().startswith("0x"):
            k = int(k, 16)
        out.append(key_name(k) if isinstance(k, int) else str(k))
    return row.name, out


def scan(data, db, log):
    """Rows (index, type, model hash, particle hash, group name, emitters) of the icon table; raises when the exe has none."""
    found = [(o, read_table(data, o)) for o in find_tables(data)]
    found = [(o, r) for o, r in found if looks_like_icons(r)]
    if not found:
        raise RuntimeError("no table of event icons in this exe (types 1..17, no models, particle hashes)")
    if len(found) > 1:
        log("%d candidate tables, using the first (file offset 0x%x)" % (len(found), found[0][0]))
    offset, records = found[0]
    rows = []
    for i, (t, m, p) in enumerate(records):
        name, emitters = group_info(db, p)
        rows.append([i + 1, t, "0x%08x" % m, "0x%08x" % p, name, " ".join(emitters)])
    log("icon table at file offset 0x%x, %d records, %d groups found in the attribute bins" % (offset, len(rows), sum(1 for r in rows if r[4])))
    return rows


def emitter_fields(db, rows):
    """(emitter, field, value) of every emitter the icon groups name."""
    from common.gfx import world_effects
    from common.hash.hashing import vlt_hash
    out = []
    for name in sorted(set(n for r in rows for n in r[5].split())):
        row = db.find("emitterdata", vlt_hash(name)) if db is not None else None
        if row is not None:
            out += [(name, k, repr(v)) for k, v in sorted(world_effects._fields(row).items())]
    return out


def find_exe(folder):
    for n in EXE_NAMES:
        p = os.path.join(folder, n)
        if os.path.isfile(p):
            return p
    return None


def main():
    ap = argparse.ArgumentParser(description="The event icon table of the Carbon exe (icon type -> particle effect group), named with the attribute bins.")
    ap.add_argument("folder", help="the game folder (with GLOBAL and the exe)")
    ap.add_argument("--exe", help="the exe if it is not NFSC.exe / speed.exe in the folder")
    ap.add_argument("--out", help="output folder (default outputs/exe_icon_table/)")
    args = ap.parse_args()
    exe = args.exe or find_exe(args.folder)
    if not exe or not os.path.isfile(exe):
        raise SystemExit("no NFSC.exe or speed.exe in %s (give it with --exe)" % args.folder)
    with open(exe, "rb") as f:
        data = f.read()
    try:
        import nfs_vlt
        db = nfs_vlt.load_game(args.folder, "CARBON")
    except Exception as exc:
        print("attribute bins not read (%s: %s), the groups stay unnamed" % (type(exc).__name__, str(exc)[:80]))
        db = None
    rows = scan(data, db, print)
    out = _pl.Path(args.out) if args.out else out_dir("exe_icon_table")
    out.mkdir(parents=True, exist_ok=True)
    (out / "exe_icon_table.tsv").write_text("index\ttype\tmodel_hash\tparticle_hash\tgroup\temitters\n" + "\n".join("\t".join(str(c) for c in r) for r in rows) + "\n",
                                           encoding="utf-8")
    fields = emitter_fields(db, rows)
    (out / "exe_icon_emitters.tsv").write_text("emitter\tfield\tvalue\n" + "".join("%s\t%s\t%s\n" % f for f in fields), encoding="utf-8")
    for r in rows:
        print("%2d  %s  %-34s %s" % (r[0], r[3], r[4] or "(not in the bins)", r[5]))
    print("written to %s" % out)


if __name__ == "__main__":
    main()
