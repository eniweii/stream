"""Texture packs (TPK, chunk 0xB3300000) of the Black Box games, decoded the way Ternary's tpk.js does it.

    packs = find(data)                    # every pack in a file (loose or inside other chunks)
    for t in packs[0].textures(): ...     # Texture: name, key, w, h, format, mips, scrolling ...
    img = packs[0].image(key)             # (w, h, rgba bytes) of the top mip level, or None

What this reads, PC only: PLAIN packs (headers in 0x33310004, pixels in 0x33320002) and COMPRESSED packs (0x33310003: every slot is
a JDLZ/HUFF/COMP/RefPack blob, or a run of blocks, that ends in the texture's header; every car's TEXTURES.BIN), pack versions
5 to 8 (Underground 2, Most Wanted, Carbon, ProStreet's header layout).
Not read yet, and said so, never skipped: World's and Undercover's header (version 9), the consoles (PS2, Xbox, GameCube,
Xbox 360) and ATI2. A texture of such a pack is listed with the reason in Texture.problem; image() returns None for it.
"""
import struct

import numpy as np

from ..pack import unpack as _pk

TPK, INFO, DATA = 0xB3300000, 0xB3310000, 0xB3320000
HEADER, KEYS, COMPSLOTS, TEXHEADERS, PLATINFO = 0x33310001, 0x33310002, 0x33310003, 0x33310004, 0x33310005
PIXELS = 0x33320002
FORMATS = {8: "P8", 128: "P8", 129: "P8", 32: "ARGB32", 34: "DXT1", 36: "DXT3", 38: "DXT5", 39: "ATI2", 4: "P4", 16: "16-bit"}
USAGE = {0: "none", 1: "punch-through", 2: "blended"}
SCROLL = {0: "", 1: "smooth", 2: "steps", 3: "fixed"}


def chunks(data, start=0, end=None):
    end = len(data) if end is None else end
    off = start
    while off + 8 <= end:
        cid, size = struct.unpack_from("<II", data, off)
        body = off + 8
        if body + size > end:
            return
        yield cid, off, body, size, body + size
        off = body + size


def align_pad(offset, align):
    return (align - offset % align) % align


def cstr(data, off, limit):
    end = data.find(b"\0", off, off + limit)
    return bytes(data[off:end if end >= 0 else off + limit]).decode("latin-1")


class Texture(object):
    def __init__(self):
        self.name = ""
        self.key = 0
        self.w = self.h = self.mips = 0
        self.format = 0
        self.usage = self.blend = 0
        self.offset = self.size = self.palette_offset = self.palette_size = 0
        self.scroll_type = self.scroll_step = self.scroll_s = self.scroll_t = self.offset_s = self.offset_t = 0
        self.scale_s = self.scale_t = 0         # type 3 (fixed): 256 is 1.0
        self.problem = ""
        self.data = None
        self.palette = None

    @property
    def format_name(self):
        return FORMATS.get(self.format, str(self.format))

    def scrolling(self):
        """{'kind', 's', 't', 'step'} for a texture that moves on its own (units of the game, Ternary's Pack.scroll) or None."""
        if not self.scroll_type or self.scroll_type > 3:
            return None
        if self.scroll_type == 3:
            return dict(kind="fixed", s=-self.offset_s / 1024.0, t=-self.offset_t / 1024.0, step=0)
        s, t = self.scroll_s / 1024.0, self.scroll_t / 1024.0
        return dict(kind=SCROLL[self.scroll_type], s=s, t=t, step=self.scroll_step / 256.0) if (s or t) else None


def header8(b, h):
    """Carbon's texture header (pack version 8): the headers follow one another, 0x59 + name length bytes each."""
    t = Texture()
    n = b[h + 0x58]
    t.name = cstr(b, h + 0x59, max(1, n))
    i32 = lambda o: struct.unpack_from("<i", b, h + o)[0]
    i16 = lambda o: struct.unpack_from("<h", b, h + o)[0]
    t.key = struct.unpack_from("<I", b, h + 0x0C)[0]
    t.offset, t.palette_offset, t.size, t.palette_size = i32(0x14), i32(0x18), i32(0x1C), i32(0x20)
    t.w, t.h = i16(0x28), i16(0x2A)
    t.format, t.mips = b[h + 0x2E], b[h + 0x32]
    t.usage, t.blend = b[h + 0x39], struct.unpack_from("<b", b, h + 0x3A)[0]
    t.scroll_type = b[h + 0x36]
    t.scroll_step, t.scroll_s, t.scroll_t, t.offset_s, t.offset_t = i16(0x3C), i16(0x3E), i16(0x40), i16(0x42), i16(0x44)
    t.scale_s, t.scale_t = i16(0x46), i16(0x48)
    return t


def header_old(b, h):
    """Underground 2 / Most Wanted: headers of 0x7C bytes."""
    t = Texture()
    i32 = lambda o: struct.unpack_from("<i", b, h + o)[0]
    i16 = lambda o: struct.unpack_from("<h", b, h + o)[0]
    t.name = cstr(b, h + 0x0C, 24)
    t.key = struct.unpack_from("<I", b, h + 0x24)[0]
    t.offset, t.palette_offset, t.size, t.palette_size = i32(0x30), i32(0x34), i32(0x38), i32(0x3C)
    t.w, t.h = i16(0x44), i16(0x46)
    t.format, t.mips = b[h + 0x4A], b[h + 0x4E]
    t.usage, t.blend = b[h + 0x55], struct.unpack_from("<b", b, h + 0x56)[0]
    t.scroll_type = b[h + 0x52]
    t.scroll_step, t.scroll_s, t.scroll_t, t.offset_s, t.offset_t = i16(0x58), i16(0x5A), i16(0x5C), i16(0x5E), i16(0x60)
    return t


TAILS = [(0x9C, "PC"), (0xB8, "Xbox"), (0xD0, "PS2"), (0xD4, "PC"), (0xE4, "GameCube"), (0x94, "PC")]


def _is_xenon(b, o):
    """A platform record of 0x20 bytes is the PC's or the Xbox 360's: the PC has four letters (FOURCC) or a small number at +0x14."""
    if o + 0x18 > len(b):
        return False
    v = struct.unpack_from("<I", b, o + 0x14)[0]
    letters = all(0x20 <= b[o + 0x14 + i] <= 0x7E for i in range(4))
    return v > 0xFFFF and not letters


class Pack(object):
    def __init__(self, data, start, end):
        self.data, self.start, self.end = data, start, end
        self.version = 5
        self.name = self.filename = ""
        self.compressed = False
        self.platform = "PC"
        self.problems = []
        self._tex = []
        self._parse()

    def _parse(self):
        b = self.data
        info = pix = None
        for cid, off, body, size, end in chunks(b, self.start + 8, self.end):
            if cid == INFO:
                info = (body, end)
            elif cid == DATA:
                for c2, o2, b2, s2, e2 in chunks(b, body, end):
                    if c2 == PIXELS:
                        pix = b2 + 0x78
        if info is None:
            self.problems.append("no info chunk (0xB3310000)")
            return
        count, heads, plat, slots = 0, None, None, []
        for cid, off, body, size, end in chunks(b, info[0], info[1]):
            if cid == HEADER:
                o = body + align_pad(body - self.start, 0x10)
                if o + 0x60 <= end:
                    self.version = struct.unpack_from("<i", b, o)[0]
                    self.name = cstr(b, o + 4, 0x1C)
                    self.filename = cstr(b, o + 0x20, 0x40)
            elif cid == KEYS:
                count = size >> 3
            elif cid == COMPSLOTS:
                self.compressed = True
                step = 20 if count and size == count * 20 else 36 if count and size == count * 36 else 24
                if step != 24:
                    self.problems.append("slots of %d bytes (Underground 1 / World) are not read yet" % step)
                else:
                    for i in range(size // 24):
                        o = body + 24 * i
                        key, rel, enc = struct.unpack_from("<Iii", b, o)
                        slots.append((key, self.start + rel, enc, b[o + 17], struct.unpack_from("<I", b, o + 12)[0]))
            elif cid == TEXHEADERS:
                heads = (body, end, size)
            elif cid == PLATINFO:
                plat = (body, size)
        if heads is None:
            if slots:
                self._from_slots(slots)
            return
        body, end, size = heads
        if self.version >= 9:
            self.problems.append("pack version %d (World / Undercover headers) is not read yet" % self.version)
            return
        offsets = []
        if self.version >= 8:
            h = body
            while h + 0x59 <= end:
                offsets.append(h)
                h += 0x59 + b[h + 0x58]
        else:
            offsets = [body + i * 0x7C for i in range(size // 0x7C)]
        n = len(offsets)
        if plat is not None and n and plat[1] % n == 0:
            stride = plat[1] // n
            names = {0x54: "PS2", 0x3C: "Xbox/GameCube", 0x34: "GameCube", 0x68: "GameCube (Wii)"}
            if stride in names:
                self.platform = names[stride]
            elif stride == 0x20 and _is_xenon(b, plat[0]):
                self.platform = "Xbox 360"
            if self.platform != "PC":
                self.problems.append("platform %s is not read yet" % self.platform)
        mv = memoryview(b)                      # pixel data stays a view into the file: a world file has thousands of textures
        for h in offsets:
            t = header8(b, h) if self.version >= 8 else header_old(b, h)
            if self.platform != "PC":
                t.problem = "platform %s" % self.platform
            elif self.compressed and pix is None:
                t.problem = "compressed slot"
            elif pix is None:
                t.problem = "no pixel chunk"
            else:
                t.data = mv[pix + t.offset:pix + t.offset + t.size]
                if t.palette_size and t.palette_offset >= 0:
                    t.palette = mv[pix + t.palette_offset:pix + t.palette_offset + t.palette_size]
                if len(t.data) < t.size:
                    t.problem = "pixels run past the pack"
            self._tex.append(t)

    def _from_slots(self, slots):
        """Compressed pack: every slot unpacks to the pixels followed by the texture's header and platform record."""
        b = self.data
        key_at = 0x0C if self.version >= 8 else 0x24
        seen = set()
        for key, off, enc, flags, dec in slots:
            if key in seen:
                continue
            seen.add(key)
            t = Texture()
            t.key = key
            try:
                blob = b[off:off + enc]
                raw = _pk.block_run(b, off, off + enc, dec) if (flags == 2 and _pk.is_block(b, off) and dec) else _pk.unpack(blob)
                tail = next(((n, pl) for n, pl in TAILS if len(raw) >= n and struct.unpack_from("<I", raw, len(raw) - n + key_at)[0] == key), None)
                if tail is None:
                    raise ValueError("no texture header at the end of the slot")
                if tail[1] != "PC":
                    t.problem = "platform %s" % tail[1]
                    self.platform = tail[1]
                else:
                    h = len(raw) - tail[0]
                    full = header8(raw, h) if self.version >= 8 else header_old(raw, h)
                    full.key = key
                    t = full
                    pal_off = 0
                    dat_off = 0
                    if t.palette_size:
                        if t.palette_offset > t.palette_size:
                            pal_off = t.palette_offset - t.offset
                        else:
                            dat_off = t.offset - t.palette_offset
                        t.palette = memoryview(raw)[pal_off:pal_off + t.palette_size]
                    t.data = memoryview(raw)[dat_off:dat_off + t.size]
                    if len(t.data) < t.size:
                        t.problem = "pixels run past the slot"
            except (ValueError, IndexError, struct.error) as exc:
                t.problem = str(exc)
                t.name = t.name or "0x%08X" % key
            self._tex.append(t)

    def textures(self):
        return list(self._tex)

    def get(self, key):
        return next((t for t in self._tex if t.key == key), None)

    def image(self, key):
        t = self.get(key)
        return decode(t) if t is not None else None


def find(data):
    """Every texture pack of a file: [Pack]. Chunks that hold other chunks are searched; car geometry (0x80134000) is skipped."""
    out = []

    def walk(start, end):
        for cid, off, body, size, e in chunks(data, start, end):
            if cid == TPK:
                out.append(Pack(data, off, e))
            elif cid != 0x80134000 and (cid & 0x80000000) and size > 8:
                walk(body, e)
    walk(0, len(data))
    return out


# ------------------------------------------------------------------------------------------------ pixels
def _rgb565(c):
    r, g, b = (c >> 11) & 31, (c >> 5) & 63, c & 31
    return np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)], axis=-1).astype(np.uint8)


def dxt(src, w, h, fmt):
    """DXT1 (34), DXT3 (36), DXT5 (38) to RGBA bytes, the top mip level."""
    bw, bh = max(1, (w + 3) >> 2), max(1, (h + 3) >> 2)
    bs = 8 if fmt == 34 else 16
    raw = np.zeros(bw * bh * bs, np.uint8)
    chunk = np.frombuffer(bytes(src[:bw * bh * bs]), np.uint8)
    raw[:len(chunk)] = chunk
    blocks = raw.reshape(-1, bs)
    cb = blocks if fmt == 34 else blocks[:, 8:]
    c0 = cb[:, 0].astype(np.uint16) | (cb[:, 1].astype(np.uint16) << 8)
    c1 = cb[:, 2].astype(np.uint16) | (cb[:, 3].astype(np.uint16) << 8)
    bits = cb[:, 4].astype(np.uint32) | (cb[:, 5].astype(np.uint32) << 8) | (cb[:, 6].astype(np.uint32) << 16) | (cb[:, 7].astype(np.uint32) << 24)
    col0, col1 = _rgb565(c0).astype(np.int32), _rgb565(c1).astype(np.int32)
    pal = np.zeros((len(blocks), 4, 4), np.int32)          # block, entry, rgba
    pal[:, 0, :3], pal[:, 1, :3] = col0, col1
    four = (c0 > c1) | (fmt != 34)
    pal[:, 2, :3] = np.where(four[:, None], (2 * col0 + col1) // 3, (col0 + col1) >> 1)
    pal[:, 3, :3] = np.where(four[:, None], (col0 + 2 * col1) // 3, 0)
    pal[:, :3, 3] = 255
    pal[:, 3, 3] = np.where(four, 255, 0)
    shifts = (2 * np.arange(16, dtype=np.uint32))[None, :]
    idx = ((bits[:, None] >> shifts) & 3).astype(np.int64)  # block, pixel
    rgba = np.take_along_axis(pal, idx[:, :, None].repeat(4, axis=2), axis=1)   # block, pixel, rgba
    if fmt == 36:
        a = np.zeros((len(blocks), 16), np.int32)
        a[:, 0::2], a[:, 1::2] = (blocks[:, :8] & 15) * 17, (blocks[:, :8] >> 4) * 17
        rgba[:, :, 3] = a
    elif fmt == 38:
        a0, a1 = blocks[:, 0].astype(np.int32), blocks[:, 1].astype(np.int32)
        ap = np.zeros((len(blocks), 8), np.int32)
        ap[:, 0], ap[:, 1] = a0, a1
        for i in range(1, 7):
            ap[:, i + 1] = np.where(a0 > a1, ((7 - i) * a0 + i * a1) // 7, ((5 - i) * a0 + i * a1) // 5 if i < 5 else 0)
        ap[:, 6] = np.where(a0 > a1, ap[:, 6], 0)
        ap[:, 7] = np.where(a0 > a1, ap[:, 7], 255)
        lo = blocks[:, 2].astype(np.uint32) | (blocks[:, 3].astype(np.uint32) << 8) | (blocks[:, 4].astype(np.uint32) << 16)
        hi = blocks[:, 5].astype(np.uint32) | (blocks[:, 6].astype(np.uint32) << 8) | (blocks[:, 7].astype(np.uint32) << 16)
        sh = (3 * np.arange(8, dtype=np.uint32))[None, :]
        ai = np.concatenate([((lo[:, None] >> sh) & 7), ((hi[:, None] >> sh) & 7)], axis=1).astype(np.int64)
        rgba[:, :, 3] = np.take_along_axis(ap, ai, axis=1)
    img = rgba.reshape(bh, bw, 4, 4, 4).transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 4)
    return np.clip(img[:h, :w], 0, 255).astype(np.uint8).tobytes()


def decode(t):
    """(w, h, rgba bytes) of a texture's top mip level, or None (problem says why)."""
    if t is None or t.data is None or t.problem:
        return None
    w, h = t.w, t.h
    if not (0 < w <= 4096 and 0 < h <= 4096):
        return None
    d = t.data
    if t.format in (34, 36, 38):
        return w, h, dxt(d, w, h, t.format)
    if t.format == 32 and len(d) >= w * h * 4:
        a = np.frombuffer(bytes(d[:w * h * 4]), np.uint8).reshape(-1, 4)
        return w, h, np.stack([a[:, 2], a[:, 1], a[:, 0], a[:, 3]], axis=1).tobytes()
    if t.format in (8, 128, 129) and t.palette is not None and len(t.palette) >= 1024 and len(d) >= w * h:
        p = np.frombuffer(bytes(t.palette[:1024]), np.uint8).reshape(256, 4)
        idx = np.frombuffer(bytes(d[:w * h]), np.uint8)
        px = p[idx]
        return w, h, np.stack([px[:, 2], px[:, 1], px[:, 0], px[:, 3]], axis=1).tobytes()
    return None


def summary(packs):
    lines = []
    for i, p in enumerate(packs):
        lines.append("pack %d: %s  version %d  file %s  %d textures%s" % (i, p.name, p.version, p.filename, len(p.textures()), "  [compressed]" if p.compressed else ""))
        for pr in p.problems:
            lines.append("  not read: %s" % pr)
        for t in p.textures():
            sc = t.scrolling()
            lines.append("  %-34s 0x%08X %5dx%-5d %-7s mips %d  alpha %s%s%s" % (
                t.name, t.key, t.w, t.h, t.format_name, max(1, t.mips), USAGE.get(t.usage, t.usage),
                "  scroll %s" % sc["kind"] if sc else "", "  (%s)" % t.problem if t.problem else ""))
    return "\n".join(lines)
