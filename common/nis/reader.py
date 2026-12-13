"""Black Box NIS scenes (NIS/Scene_<name>_BundleB.bun): decoded the way Ternary's nis.js does it (SPEED2.EXE reference).

    scene = read(open("Scene_ArrestM34NG_BundleB.bun", "rb").read())
    scene.head, scene.entities, scene.banks, scene.skeletons, scene.chunks

Read-only. This first part decodes the structure: chunk list, scene head, who stands where, animation banks (name, channel
type, frame count), skeletons (bones, parents, rest pose, names). Channel VALUES (delta decoding) and the models and texture
packs are not read here yet; summary() says so, gaps are listed, never skipped.

Banks are small ELF objects whose pointers are relocations (the section data may be big endian on console builds).
Chunk ids and sizes are little endian on PC. Game differences (Carbon vs Most Wanted heads) are in head().
"""
import struct

from ..hash.hashing import bin_hash

ID_ANIMS = 0xE34010
ID_SKELETONS = 0xE34009
ID_SCENE = 0x80037020
ID_HEAD = 0x37030
ID_ENTITIES = 0x37040
ID_SCENE_CAMS = 0x8003B201
ID_PADDING = 0xB3300000
ENTITY = 144
CHANNEL_NAMES = {10: "DELTALERP", 11: "DELTAQUAT", 15: "COMPOUND", 17: "DELTAQ", 20: "DELTAF3", 21: "DELTAF1"}


def chunks(data, start=0, end=None):
    """Yield (id, off, body, size, end) for the chunks between start and end (a chunk that runs past the end stops the walk)."""
    end = len(data) if end is None else end
    off = start
    while off + 8 <= end:
        cid, size = struct.unpack_from("<II", data, off)
        body = off + 8
        if body + size > end:
            return
        yield cid, off, body, size, body + size
        off = body + size


def cstr(data, off, limit=256):
    end = data.find(b"\0", off, off + limit)
    return data[off:end if end >= 0 else off + limit].decode("latin-1")


def padding(data, o):
    """Chunks start with bytes of 0x11 up to their alignment."""
    n = 0
    while o + n < len(data) and data[o + n] == 0x11 and n < 0x80:
        n += 1
    return n


class Elf(object):
    """The small ELF object of a bank: sections, symbols and the relocations that make its pointers."""
    def __init__(self, data, le=True):
        at = data.find(b"\x7fELF")
        if at < 0:
            raise ValueError("no ELF object in this bank")
        self.e = e = bytes(data[at:])
        self.le = le
        self.end = "<" if le else ">"
        shoff, = struct.unpack_from("<I", e, 0x20)
        shnum, = struct.unpack_from("<H", e, 0x30)
        self.secs = []
        for k in range(shnum):
            o = shoff + 40 * k
            typ, = struct.unpack_from("<I", e, o + 4)
            off, size, link, info = struct.unpack_from("<IIII", e, o + 16)
            self.secs.append(dict(type=typ, off=off, size=size, link=link, info=info))
        self.symbols = []
        sym = next((s for s in self.secs if s["type"] == 2), None)
        if sym:
            strtab = self.secs[sym["link"]]["off"]
            for k in range(sym["size"] // 16):
                o = sym["off"] + 16 * k
                name_off, value = struct.unpack_from("<II", e, o)
                shndx, = struct.unpack_from("<H", e, o + 14)
                self.symbols.append(dict(name=cstr(e, strtab + name_off, 256), value=value, sec=shndx))
        self.relocs = {}
        for s in self.secs:
            if s["type"] != 9:
                continue
            m = self.relocs.setdefault(s["info"], {})
            for k in range(s["size"] // 8):
                off, info = struct.unpack_from("<II", e, s["off"] + 8 * k)
                m[off] = info >> 8

    def u32(self, o):
        return struct.unpack_from(self.end + "I", self.e, o)[0]

    def i32(self, o):
        return struct.unpack_from(self.end + "i", self.e, o)[0]

    def u16(self, o):
        return struct.unpack_from(self.end + "H", self.e, o)[0]

    def f32(self, o):
        return struct.unpack_from(self.end + "f", self.e, o)[0]

    def ptr(self, sec, off):
        """Where the pointer at (section, offset) goes: (section, offset), or None when the word there is no pointer."""
        r = self.relocs.get(sec, {}).get(off)
        if r is None:
            return None
        s = self.symbols[r]
        return (s["sec"], s["value"] + struct.unpack_from("<I", self.e, self.secs[sec]["off"] + off)[0])

    def abs(self, p):
        return self.secs[p[0]]["off"] + p[1]

    def sym(self, ending):
        return next((s for s in self.symbols if s["name"].endswith(ending)), None)


def bank(elf):
    """Animations of a bank: [(name, place)]. Underground 1's bank head is 4 bytes shorter."""
    s = elf.sym("bank")
    if not s:
        return []
    base = elf.secs[s["sec"]]["off"] + s["value"]
    size, count = elf.u32(base), elf.u32(base + 4)
    short = size == 0x18
    chans = elf.ptr(s["sec"], s["value"] + (0x0C if short else 0x10))
    names = elf.ptr(s["sec"], s["value"] + (0x10 if short else 0x14))
    out = []
    if not chans or not names:
        return out
    for i in range(count):
        a, n = elf.ptr(chans[0], chans[1] + 4 * i), elf.ptr(names[0], names[1] + 4 * i)
        if a and n:
            out.append((cstr(elf.e, elf.abs(n), 200), a))
    return out


def channel_info(elf, place):
    """Type, frame count and, for a compound channel, the kids of a channel. Values are not decoded yet."""
    o = elf.abs(place)
    typ = elf.u16(o)
    info = dict(type=typ, kind=CHANNEL_NAMES.get(typ, "type %d" % typ))
    if typ == 15:
        count = elf.u16(o + 8)
        kids = []
        for i in range(count):
            p = elf.ptr(place[0], place[1] + 12 + 4 * i)
            if p:
                kids.append(channel_info(elf, p))
        info["kids"] = kids
        info["frames"] = max([k["frames"] for k in kids] or [0])
    else:
        info["frames"] = elf.u16(o + 8)
    return info


def skeletons(elf):
    """__Skeleton:::<name>: +8 bones, +16 bones of 112 bytes: scale, parent, rotation, translation, index, inverse of the rest pose."""
    out = []
    for s in elf.symbols:
        if not s["name"].startswith("__Skeleton:::"):
            continue
        name = s["name"][13:]
        at = elf.secs[s["sec"]]["off"] + s["value"]
        n = elf.i32(at + 8)
        if not 0 < n < 1000:
            continue
        parent, rest, rest_pose, inverse = [], [], [], []
        for i in range(n):
            o = at + 16 + 112 * i
            parent.append(elf.i32(o + 12))
            rest_pose += [elf.f32(o + 4 * j) for j in range(3)] + [1.0] + [elf.f32(o + 16 + 4 * j) for j in range(4)] + \
                [elf.f32(o + 32 + 4 * j) for j in range(3)] + [1.0]
            inverse.append([[elf.f32(o + 48 + 16 * r + 4 * c) for c in range(4)] for r in range(4)])
            rest.append(dict(scale=[elf.f32(o + 4 * j) for j in range(3)],
                             rotation=[elf.f32(o + 16 + 4 * j) for j in range(4)],
                             translation=[elf.f32(o + 32 + 4 * j) for j in range(3)]))
        names = [""] * n
        pre = "__Bone:::%s." % name
        for b in elf.symbols:
            if b["name"].startswith(pre):
                k = elf.u32(elf.secs[b["sec"]]["off"] + b["value"])
                if k < n:
                    names[k] = b["name"][len(pre):]
        out.append(dict(name=name, hash=bin_hash(name), count=n, parent=parent, rest=rest, names=names, rest_pose=rest_pose, inverse=inverse))
    return out


def head(data, body):
    """The scene head (chunk 0x37030), Carbon layout; other games differ (see Ternary nis.js head())."""
    b = body + padding(data, body)
    word = lambda o: struct.unpack_from("<I", data, b + o)[0]
    return dict(hash=word(0), name=cstr(data, b + 4, 24), kind=word(28), has_cars=word(32), cars=word(36), total=word(40),
                text=cstr(data, b + 60, 120))


def entities(data, body, end):
    """Who stands where, 144 bytes a record (CBasicCharacterAnimEntity::Init)."""
    out = []
    o = body + padding(data, body)
    while o + ENTITY <= end:
        u = lambda k: struct.unpack_from("<I", data, o + k)[0]
        f = lambda k: struct.unpack_from("<f", data, o + k)[0]
        out.append(dict(type=u(0), hash=u(4), flags=u(12), matrix=[f(16 + 4 * i) for i in range(16)],
                        models=[u(0x50), u(0x54), u(0x58)], anim=u(0x6C), skeleton=u(0x70), rate=f(0x74), start=f(0x78),
                        loop_a=u(0x80), loop_b=u(0x84)))
        o += ENTITY
    return out


class Scene(object):
    def __init__(self):
        self.chunks = []        # (id, size, parent id) of every chunk seen, top level and inside the scene chunk
        self.head = None
        self.entities = []
        self.banks = []         # (animation name, channel info)
        self.channels = {}      # animation name hash -> Channel (common/nis/anim), the ones that could be decoded
        self.unread = []        # names of animations whose channel type is not read
        self.skeletons = []
        self.errors = []

    def names(self):
        return dict((bin_hash(n), n) for n, _c in self.banks)


def read(data, le=True):
    """Decode the structure of a scene bundle. le: data of the ELF banks is little endian (PC); console builds are big endian."""
    sc = Scene()
    for cid, off, body, size, end in chunks(data):
        sc.chunks.append((cid, size, 0))
        try:
            if cid == ID_ANIMS:
                elf = Elf(data[body:end], le)
                from . import anim
                for name, place in bank(elf):
                    sc.banks.append((name, channel_info(elf, place)))
                    try:
                        ch = anim.channel(elf, place)
                    except (ValueError, IndexError, struct.error) as exc:
                        ch = None
                        sc.errors.append("animation %s: %s" % (name, exc))
                    if ch is None:
                        sc.unread.append(name)
                    else:
                        sc.channels[bin_hash(name)] = ch
            elif cid == ID_SKELETONS:
                sc.skeletons.extend(skeletons(Elf(data[body:end], le)))
            elif cid == ID_SCENE:
                for kid, koff, kbody, ksize, kend in chunks(data, body, end):
                    sc.chunks.append((kid, ksize, cid))
                    if kid == ID_HEAD:
                        sc.head = head(data, kbody)
                    elif kid == ID_ENTITIES:
                        sc.entities.extend(entities(data, kbody, kend))
        except (ValueError, struct.error) as exc:
            sc.errors.append("chunk 0x%X: %s" % (cid, exc))
    return sc


def models(data):
    """Solids of the model chunks (0x80134000) with the shared solid reader: [(name, vertex count, materials, texture hashes)].
    Bones and skin weights are not in the solid reader (the AssetDumper vertex format has none): see summary()."""
    from ..mpk import solids
    out = []
    for cid, off, body, size, end in chunks(data):
        if cid == 0x80134000:
            for o in solids.read_object_pack(data, body, size):
                nv = sum(len(v) for v in o.vertex_sets)
                out.append((o.name, nv, len(o.materials), len(o.texture_hashes)))
    return out


def summary(sc, data=None):
    lines = []
    if sc.head:
        h = sc.head
        lines.append("scene %s  hash 0x%08X  kind %d  cars %d (has cars %d)  total %d" % (h["name"], h["hash"], h["kind"], h["cars"], h["has_cars"], h["total"]))
        if h["text"]:
            lines.append("text: %s" % h["text"])
    else:
        lines.append("no scene head (chunk 0x80037020 / 0x37030) in this file")
    ids = {}
    for cid, size, parent in sc.chunks:
        k = (parent, cid)
        n, tot = ids.get(k, (0, 0))
        ids[k] = (n + 1, tot + size)
    lines.append("chunks:")
    for (parent, cid), (n, tot) in sorted(ids.items()):
        lines.append("  %s0x%08X  x%d  %d bytes" % ("   " if parent else "", cid, n, tot))
    names = sc.names()
    lines.append("entities: %d" % len(sc.entities))
    for e in sc.entities:
        lines.append("  type %d  hash 0x%08X  anim %s  skeleton 0x%08X  rate %.2f start %.1f  pos (%.2f, %.2f, %.2f)" % (
            e["type"], e["hash"], names.get(e["anim"], "0x%08X" % e["anim"]), e["skeleton"], e["rate"], e["start"],
            e["matrix"][12], e["matrix"][13], e["matrix"][14]))
    lines.append("animations: %d" % len(sc.banks))
    for name, ch in sc.banks:
        lines.append("  %-44s %-10s %5d frames%s" % (name, ch["kind"], ch["frames"], "  (%d channels)" % len(ch["kids"]) if "kids" in ch else ""))
    lines.append("skeletons: %d" % len(sc.skeletons))
    for s in sc.skeletons:
        lines.append("  %s  hash 0x%08X  %d bones" % (s["name"], s["hash"], s["count"]))
    if data is not None:
        try:
            ms = models(data)
            lines.append("models: %d" % len(ms))
            for name, nv, nm, nt in ms:
                lines.append("  %-30s %6d vertices  %d materials  %d textures" % (name, nv, nm, nt))
        except Exception as exc:       # the solid reader is young: say so, do not hide it
            lines.append("models: solid reader failed: %s" % exc)
    lines.append("not read yet: channel values, bones/skin weights of the models, texture packs, cameras (0x8003B201 lives in GLOBAL/InGame*.bun)")
    for e in sc.errors:
        lines.append("ERROR %s" % e)
    return "\n".join(lines)
