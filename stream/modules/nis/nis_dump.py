"""nis_dump.py - decode NIS scene bundles (NIS/Scene_<name>_BundleB.bun) and print what is in them: scene head, who stands
where, animations, skeletons, models. Files, or a game folder (all scenes of its NIS folder). Read-only; --json writes the
same as a middleman file for later tools.
"""
import argparse
import glob
import json
import os
import pathlib as _pl
import sys as _sys

_sys.path[:0] = [str(_pl.Path(__file__).resolve().parents[3] / _d) for _d in ['', 'common']]

from common.nis import reader  # noqa: E402


def scene_files(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            nis = next((os.path.join(p, n) for n in os.listdir(p) if n.lower() == "nis"), p)
            out += sorted(glob.glob(os.path.join(nis, "*.bun")))
        else:
            out.append(p)
    return out


def to_json(sc):
    return dict(head=sc.head, entities=sc.entities, skeletons=[dict(name=s["name"], hash=s["hash"], count=s["count"], parent=s["parent"], names=s["names"]) for s in sc.skeletons],
                animations=[dict(name=n, **dict((k, v) for k, v in c.items() if k != "kids"), channels=len(c.get("kids", []))) for n, c in sc.banks],
                chunks=[dict(id=i, size=z, parent=p) for i, z, p in sc.chunks], errors=sc.errors)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n\n")[0])
    ap.add_argument("paths", nargs="+", help="Scene_*_BundleB.bun files, or a game folder / its NIS folder")
    ap.add_argument("--json", metavar="DIR", help="also write <scene>.json into this folder")
    ap.add_argument("--big-endian", action="store_true", help="bank data is big endian (console builds)")
    args = ap.parse_args(argv)
    for f in scene_files(args.paths):
        data = open(f, "rb").read()
        sc = reader.read(data, le=not args.big_endian)
        print("=== %s" % os.path.basename(f))
        print(reader.summary(sc, data))
        if args.json:
            os.makedirs(args.json, exist_ok=True)
            out = os.path.join(args.json, os.path.basename(f)[:-4] + ".json")
            with open(out, "w", encoding="utf-8") as fh:
                json.dump(to_json(sc), fh, indent=1)
            print("wrote %s" % out)


if __name__ == "__main__":
    main()
