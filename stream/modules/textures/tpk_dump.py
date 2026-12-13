"""tpk_dump.py - list the texture packs of a file (a NIS bundle, a car's TEXTURES.BIN, a GLOBAL file) and write the textures as PNG.
PC plain packs only for now; compressed slots, World headers and the consoles are listed as not read.
"""
import argparse
import os
import pathlib as _pl
import sys as _sys

_sys.path[:0] = [str(_pl.Path(__file__).resolve().parents[3] / _d) for _d in ['', 'common']]

from common.tpk import reader  # noqa: E402


def write_png(path, w, h, rgba):
    from PIL import Image
    Image.frombytes("RGBA", (w, h), rgba).save(path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n\n")[0])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--png", metavar="DIR", help="write every texture that can be decoded as <pack>_<texture>.png")
    args = ap.parse_args(argv)
    for f in args.files:
        data = open(f, "rb").read()
        packs = reader.find(data)
        print("=== %s: %d pack(s)" % (os.path.basename(f), len(packs)))
        print(reader.summary(packs))
        if args.png:
            os.makedirs(args.png, exist_ok=True)
            n = 0
            for p in packs:
                for t in p.textures():
                    img = reader.decode(t)
                    if img:
                        write_png(os.path.join(args.png, "%s_%s.png" % (p.name, t.name)), *img)
                        n += 1
            print("wrote %d png into %s" % (n, args.png))


if __name__ == "__main__":
    main()
