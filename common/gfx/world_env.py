"""Textures the world takes from the GLOBAL folder by what they are called: the sky textures and the window reflection. Which file
holds them is not assumed: every texture pack and loose .dds in GLOBAL is looked at."""
import os
import re
import struct

import numpy as np

from ..pack import unpack as pk
from ..tpk import reader as tpk
from . import world_data

WINDOW = "WINDOWREFLECTION"
PACKS = (".bun", ".lzc", ".bin", ".tpk")
MAX_FILE = 256 << 20
NEEDLE = re.compile(b"SKY_|WINDOWREFLECTION", re.I)       # in a pack that is not compressed the names are there as they are


def wanted(name):
    upper = name.upper()
    return "SKY" in upper or upper == WINDOW


def read_dds(data):
    """A .dds file (DXT1 / 3 / 5 or 32-bit BGRA) as the renderer's texture dict, 'faces' holding six level lists for a cube map.
    None when it is something else."""
    if data[:4] != b"DDS " or len(data) < 128:
        return None
    h, w = struct.unpack_from("<II", data, 12)
    mips = max(1, struct.unpack_from("<I", data, 28)[0])
    fourcc, bits = data[84:88], struct.unpack_from("<I", data, 88)[0]
    cube = bool(struct.unpack_from("<I", data, 112)[0] & 0x200)
    block, name = {b"DXT1": (8, "bc1-rgba-unorm"), b"DXT3": (16, "bc2-rgba-unorm"), b"DXT5": (16, "bc3-rgba-unorm")}.get(fourcc, (0, None))
    if not block:
        if bits != 32:
            return None
        name = "bgra8unorm"
    if not (0 < w <= 4096 and 0 < h <= 4096) or (block and (w % 4 or h % 4)):
        return None
    faces, off = [], 128
    for _face in range(6 if cube else 1):
        levels, lw, lh = [], w, h
        for _mip in range(mips):
            n = max(1, (lw + 3) // 4) * max(1, (lh + 3) // 4) * block if block else lw * lh * 4
            if off + n > len(data):
                return None
            levels.append((bytes(data[off:off + n]), lw, lh))
            off += n
            lw, lh = max(1, lw // 2), max(1, lh // 2)
        faces.append(levels)
    out = dict(format=name, block=block, w=w, h=h, levels=faces[0], usage=0, blend=0)
    if cube:
        out["faces"] = faces
    return out


def name_key(name):
    """A key for a loose file, which has no texture hash of its own (the hash of its name, like the game's)."""
    h = 0xFFFFFFFF
    for c in name.encode("latin-1", "replace"):
        h = (h * 33 + c) & 0xFFFFFFFF
    return h


def scan(game_root):
    """{texture name: (key, texture dict, file below GLOBAL)} of the sky textures and the window reflection."""
    from ..game.folder import GameFolder
    top = GameFolder(game_root, "CARBON").global_dir()
    out = {}
    if not top:
        return out
    for folder, _dirs, files in os.walk(top):
        for file in sorted(files):
            path = os.path.join(folder, file)
            stem, ext = os.path.splitext(file)
            ext, where = ext.lower(), os.path.relpath(path, top)
            try:
                if ext == ".dds" and wanted(stem):
                    with open(path, "rb") as f:
                        d = read_dds(f.read())
                    if d is not None:
                        d["name"] = stem.upper()
                        out.setdefault(stem.upper(), (name_key(stem.upper()), d, where))
                elif ext in PACKS and os.path.getsize(path) <= MAX_FILE:
                    with open(path, "rb") as f:
                        data = f.read()
                    if pk.packer(data[:24]):
                        data = pk.unpack(data)
                    elif not NEEDLE.search(data):
                        continue
                    for pack in tpk.find(data):
                        for t in pack.textures():
                            if wanted(t.name) and t.name.upper() not in out:
                                d = world_data._texture(t)
                                if d is not None:
                                    d["name"] = t.name
                                    out[t.name.upper()] = (t.key, d, where)
            except Exception:           # a file that is no texture pack, or one that cannot be read: not what is looked for
                continue
    return out


def _bc1_colours(blocks, alpha_ok):
    """(n, 16, 4) uint8 of the BC1 colour part of n 8-byte blocks."""
    c = blocks[:, :4].copy().view("<u2")
    c0, c1 = c[:, 0].astype(np.int32), c[:, 1].astype(np.int32)

    def rgb(v):
        return np.stack([(v >> 11 & 31) * 255 // 31, (v >> 5 & 63) * 255 // 63, (v & 31) * 255 // 31], axis=1)
    a, b = rgb(c0), rgb(c1)
    four = (c0 > c1) | (not alpha_ok)
    table = np.zeros((len(blocks), 4, 4), np.int32)
    table[:, 0, :3], table[:, 1, :3] = a, b
    table[:, 2, :3] = np.where(four[:, None], (2 * a + b) // 3, (a + b) // 2)
    table[:, 3, :3] = np.where(four[:, None], (a + 2 * b) // 3, 0)
    table[:, :, 3] = 255
    table[~four, 3, 3] = 0
    bits = blocks[:, 4:8].copy().view("<u4")[:, 0]
    idx = (bits[:, None] >> (2 * np.arange(16))) & 3
    return np.take_along_axis(table, idx[:, :, None], axis=1).astype(np.uint8)


def decode_rgba(d):
    """The first level of an environment texture dict as (h, w, 4) uint8 RGBA."""
    raw, w, h = d["levels"][0]
    if not d["block"]:
        px = np.frombuffer(raw, np.uint8)[:w * h * 4].reshape(h, w, 4)
        return px[:, :, [2, 1, 0, 3]] if d["format"].startswith("bgra") else px.copy()
    size = d["block"]
    blocks = np.frombuffer(raw, np.uint8)[:(w // 4) * (h // 4) * size].reshape(-1, size)
    if size == 8:
        px = _bc1_colours(blocks, True)
    else:
        px = _bc1_colours(blocks[:, 8:], False)
        if d["format"].startswith("bc2"):
            nib = np.stack([blocks[:, :8] & 15, blocks[:, :8] >> 4], axis=2).reshape(-1, 16)
            px[:, :, 3] = nib * 17
        else:
            a0, a1 = blocks[:, 0].astype(np.int32), blocks[:, 1].astype(np.int32)
            bits = np.zeros(len(blocks), np.uint64)
            for i in range(6):
                bits |= blocks[:, 2 + i].astype(np.uint64) << np.uint64(8 * i)
            idx = ((bits[:, None] >> (np.uint64(3) * np.arange(16, dtype=np.uint64))) & np.uint64(7)).astype(np.int32)
            ramp = np.zeros((len(blocks), 8), np.int32)
            ramp[:, 0], ramp[:, 1] = a0, a1
            for k in range(1, 7):
                ramp[:, k + 1] = np.where(a0 > a1, ((7 - k) * a0 + k * a1) // 7, np.where(k < 5, ((5 - k) * a0 + k * a1) // 5, 0))
            ramp[:, 7] = np.where(a0 > a1, ramp[:, 7], 255)
            px[:, :, 3] = np.take_along_axis(ramp, idx, axis=1)
    out = px.reshape(h // 4, w // 4, 4, 4, 4).transpose(0, 2, 1, 3, 4).reshape(h, w, 4)
    return out


def cube_from_equirect(d, size=128):
    """A cube map dict made from a latitude / longitude picture (twice as wide as it is high). Z is up, as in the game's world:
    the picture's middle row is the horizon. A guess at how the game's window reflection is meant to be read."""
    img = decode_rgba(d).astype(np.float32)
    h, w = img.shape[:2]
    u, v = np.meshgrid((np.arange(size) + 0.5) / size * 2 - 1, (np.arange(size) + 0.5) / size * 2 - 1)
    one = np.ones_like(u)
    dirs = [(one, -v, -u), (-one, -v, u), (u, one, v), (u, -one, -v), (u, -v, one), (-u, -v, -one)]     # the cube map faces
    faces = []
    for x, y, z in dirs:
        n = np.sqrt(x * x + y * y + z * z)
        lon, lat = np.arctan2(y, x), np.arcsin(np.clip(z / n, -1, 1))
        px = np.clip(((lon / (2 * np.pi) + 0.5) * w).astype(int), 0, w - 1)
        py = np.clip(((0.5 - lat / np.pi) * h).astype(int), 0, h - 1)
        faces.append([(np.ascontiguousarray(img[py, px].astype(np.uint8)).tobytes(), size, size)])
    return dict(format="rgba8unorm", block=0, w=size, h=size, levels=faces[0], faces=faces, usage=0, blend=0, name=d.get("name", ""))
