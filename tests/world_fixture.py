"""A tiny region file and stream file in the game's chunk layouts (three always-loaded sections and two drivable ones)."""
import struct

from common.chunk import envelope as env


def chunk(cid, body):
    if isinstance(cid, bytes):
        cid = int.from_bytes(cid, "little")
    return struct.pack("<II", cid, len(body)) + body


def aligned(cid, payload, at):
    """A chunk whose payload starts on a 0x10 boundary of the file when the chunk header is at `at`."""
    return chunk(cid, bytes(-(at + 8) % 16) + payload)


def quad_solid(at, name, h, texture, corners, color=0xFF808080, effect=0, normal_map=0, flares=()):
    """One object pack with one solid: a textured quad."""
    out_at = at + 8 + 8                                          # pack header, object header
    header = bytearray(0xC0)
    header[0x0C] = 0x16
    struct.pack_into("<I", header, 0x10, h)
    header[0xA0:0xA0 + len(name)] = name.encode()
    parts = aligned(0x134011, bytes(header), out_at)
    parts += chunk(0x134012, struct.pack("<II", texture, 0) + (struct.pack("<II", normal_map, 0) if normal_map else b""))
    plat_at = out_at + len(parts) + 8
    entry = bytearray(144)
    struct.pack_into("<H", entry, 0x30, effect)
    if normal_map:
        entry[0x19] = 1
    struct.pack_into("<I", entry, 0x40, 4)
    struct.pack_into("<I", entry, 0x60, 2)
    plat = aligned(0x134B02, bytes(entry), plat_at)
    tail = struct.pack("<4f", 1, 0, 0, 1) if effect in (1, 3) else b""          # tangent and handedness
    verts = b"".join(struct.pack("<6fI2f", *p, 0, 0, 1, color, u, v) + tail for p, (u, v) in zip(corners, ((0, 0), (1, 0), (1, 1), (0, 1))))
    if effect == 25:                                                          # glass: position, uv, colour, normal
        verts = b"".join(struct.pack("<5fI3f", *p, u, v, color, 0, 0, 1) for p, (u, v) in zip(corners, ((0, 0), (1, 0), (1, 1), (0, 1))))
    plat += aligned(0x134B01, verts, plat_at + len(plat))
    plat += aligned(0x134B03, struct.pack("<6H", 0, 1, 2, 0, 2, 3), plat_at + len(plat))
    if flares:                                                                # position markers (relative to the pivot, 0)
        rows = b"".join(struct.pack("<Iif", 0x1234, iparam, 0.0) + bytes(4) + struct.pack("<16f", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, *pos, 1)
                        for pos, iparam in flares)
        parts += aligned(0x13401A, rows, out_at + len(parts))
    parts += chunk(0x80134100, plat)
    return chunk(0x80134000, chunk(0x80134010, parts))


def texture_pack(key, name="CHECK", size=16, scroll=None, variant=False):
    """A plain Carbon texture pack with one DXT1 checker texture (variant: red and blue). scroll: (type, time step, speed s, speed t,
    offset s, offset t, scale s, scale t) as the header holds them."""
    def block(c):
        return struct.pack("<HHI", c, c, 0)
    pixels = b"".join(block((0xF800 if (x + y) % 2 else 0x001F) if variant else (0xFFFF if (x + y) % 2 else 0x7BEF)) for y in range(size // 4) for x in range(size // 4))
    head = bytearray(0x59)
    struct.pack_into("<I", head, 0x0C, key)
    struct.pack_into("<ii", head, 0x14, 0, -1)
    struct.pack_into("<i", head, 0x1C, len(pixels))
    struct.pack_into("<hh", head, 0x28, size, size)
    head[0x2E], head[0x32], head[0x58] = 34, 1, len(name) + 1
    if scroll:
        head[0x36] = scroll[0]
        struct.pack_into("<7h", head, 0x3C, *scroll[1:])
    info = chunk(0x33310001, bytes(8) + struct.pack("<i", 8) + bytes(0x60)) + chunk(0x33310002, struct.pack("<II", key, 0))
    info += chunk(0x33310004, bytes(head) + name.encode() + b"\0")
    return chunk(0xB3300000, chunk(0xB3310000, info) + chunk(0xB3320000, chunk(0x33320002, bytes(0x78) + pixels)))


def anim_pack(key, fps, frames, name="ANIM"):
    """A TextureAnimPack: the header chunk and its frame table."""
    head = bytearray(0x20)
    head[0x08:0x08 + len(name)] = name.encode()
    struct.pack_into("<IBBB", head, 0x18, key, len(frames), fps, 0)
    return chunk(0x33312001, bytes(head)) + chunk(0x33312002, b"".join(struct.pack("<III", k, 0, 0) for k in frames))


def scenery(at, number, keys, instances):
    """A 0x80034100 section at file offset `at`. instances: [(info index, position, flags)]."""
    head = chunk(0x34101, bytes(12) + struct.pack("<i", number))
    infos = chunk(0x34102, b"".join(("OBJ%d" % i).encode().ljust(24, b"\0") + struct.pack("<IIII", k, 0, 0, 0) + bytes(0x48 - 40)
                                    for i, k in enumerate(keys)))
    records = b""
    for info, pos, flags, *guid in instances:
        r = bytearray(0x60)
        struct.pack_into("<fffI", r, 0, pos[0] - 20, pos[1] - 20, pos[2] - 1, flags)
        struct.pack_into("<fff", r, 0x10, pos[0] + 20, pos[1] + 20, pos[2] + 10)
        struct.pack_into("<fff", r, 0x20, *pos)
        struct.pack_into("<9f", r, 0x2C, 1, 0, 0, 0, 1, 0, 0, 0, 1)
        struct.pack_into("<h", r, 0x54, info)
        if guid:
            struct.pack_into("<I", r, 0x50, guid[0])
        records += bytes(r)
    inner = head + infos
    inner += aligned(0x34103, records, at + 8 + len(inner))
    return chunk(0x80034100, inner)


def square(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def anim_node(key, guid, transform, speed=(0, 0, 0), angle=0, time_scale=16, frames=(), flags=0):
    """A world_anim rt_node (0x37250) of the first tree: transform is 16 floats (row vectors), frames 16 floats each."""
    raw = struct.pack("<16f", *transform) + struct.pack("<IbBBB3IIIhhhHIIhHBBh", key, 0, time_scale, flags, 0, 0, 0, 0, 0, guid, *speed, 0,
                                                        len(frames), 0, angle, 0, 0, 0, 0)
    return chunk(0x37250, struct.pack("<I", 0x11111111) + raw)


def anim_section(nodes):
    """Section 2400's body: a counts chunk, then every (node bytes, frames or ()), the frames chunk aligned like the game's."""
    out = chunk(0x37260, struct.pack("<II", 0x11111111, len(nodes)))
    for node, frames in nodes:
        out += node
        if frames:
            out += aligned(0x37240, struct.pack("<%df" % (16 * len(frames)), *[v for f in frames for v in f]), len(out))
    return out


def translate(x, y, z):
    return [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1]


def build(folder, motion=False, texture=None, effect=0):
    """Writes L5RA.BUN and STREAML5RA.BUN into folder, returns their paths. motion: the wall of section 102 (guid 0xA11) spins
    around the vertical at 90 degrees per second, a second guid (0xA12) has three authored frames. texture: "scroll" (the checker
    texture scrolls smoothly in s) or "swap" (it is frame 0 of a pack of two, 4 frames per second)."""
    tex = 0x7E57
    ground = [(-20, -20, 0), (20, -20, 0), (20, 20, 0), (-20, 20, 0)]
    wall = [(-2, 0, 0), (2, 0, 0), (2, 0, 8), (-2, 0, 8)]
    pack = texture_pack(tex, scroll=(1, 0, 1000, 0, 0, 0, 0, 0) if texture == "scroll" else None)
    if texture == "swap":
        pack += texture_pack(tex + 1, "OTHER", variant=True) + anim_pack(0xA9, 4, [tex, tex + 1])
    sections = {2500: pack, 2400: chunk(0x0003414D, bytes(8)), 2600: chunk(0x0003414D, bytes(8))}
    if motion:
        sections[2400] += anim_section([(anim_node(7, 0xA11, translate(10, 5, 0), speed=(0, 0, 90)), ()),
                                        (anim_node(8, 0xA12, translate(0, 0, 0), frames=[translate(0, 0, 0), translate(10, 0, 0), translate(20, 0, 0)]),
                                         [translate(0, 0, 0), translate(10, 0, 0), translate(20, 0, 0)])])
    for number, solid_hash, corners, color, places in (
            (101, 0xA1, ground, 0xFF808080, [(0, (0.0, 0.0, 0.0), 0), (0, (40.0, 0.0, 0.0), 0)]),
            (102, 0xA2, wall, 0xFF3050A0, [(0, (10.0, 5.0, 0.0), 0) + ((0xA11,) if motion else ()), (0, (-10.0, 5.0, 0.0), 1 << 1)])):
        blob = quad_solid(0, "S%d" % number, solid_hash, tex, corners, color, effect)
        sections[number] = blob + scenery(len(blob), number, [solid_hash], places)

    stream, table, offset = bytearray(), b"", 0
    for number, blob in sorted(sections.items()):
        stream += bytes(offset - len(stream)) + blob
        e = bytearray(0x5C)
        name = b"S%d" % (number % 100)
        e[:len(name)] = name
        struct.pack_into("<h", e, 8, number)
        struct.pack_into("<6i", e, 0x10, 1, offset, len(blob), len(blob), len(blob), 0)
        table += bytes(e)
        offset = (len(stream) + 0x7FF) // 0x800 * 0x800

    bounds = b""
    for number, poly in ((101, square(-20, -20, 20, 20)), (102, square(20, -20, 60, 20))):
        h = struct.pack("<iihBBhhii", 11, 11, number, len(poly), 0, 0, 0, 0, 0)
        h += struct.pack("<6f", min(p[0] for p in poly), min(p[1] for p in poly), max(p[0] for p in poly), max(p[1] for p in poly), *poly[0])
        bounds += h + b"".join(struct.pack("<ff", *p) for p in poly)
    relations = b""
    for number, visible in ((101, [101, 102]), (102, [102])):
        relations += struct.pack("<iiihBBh", 11, 11, 0, number, len(visible), len(visible), len(visible))
        relations += struct.pack("<%dh" % len(visible), *visible) + bytes(2)
    manager = struct.pack("<ii", 40, 2) + struct.pack("<hh", 101, 102)
    vis = chunk(env.BOUNDARIES_ID, bounds) + chunk(env.RELATIONS_ID, relations) + chunk(env.MANAGER_INFO_ID, manager)
    region = chunk(env.VISIBLE_SECTIONS_ID, vis) + chunk(0x34110, table)

    paths = (folder + "/L5RA.BUN", folder + "/STREAML5RA.BUN")
    for path, data in zip(paths, (region, bytes(stream))):
        with open(path, "wb") as f:
            f.write(data)
    return paths


def trigger_chunk(at, group, positions):
    """A 0x0003BC00 emitter library with one placement per position (identity orientation)."""
    body = struct.pack("<6i", 0x11111111, 0x11111111, 0, 5, len(positions), 0)
    for pos in positions:
        body += struct.pack("<I12x", group) + struct.pack("<16f", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, *pos, 1)
    return chunk(0x0003BC00, body)


def light_pack(at, lights):
    """A 0x80135000 container: [(position, (r, g, b), size, far_end)]."""
    rows = b""
    for pos, rgb, size, far in lights:
        r = bytearray(0x60)
        r[0x0C:0x10] = bytes(rgb) + b"\xff"
        struct.pack_into("<3ff", r, 0x10, *pos, size)
        struct.pack_into("<3f", r, 0x2C, 1.0, 0.0, far)
        rows += bytes(r)
    return chunk(0x80135000, aligned(0x135003, rows, at + 8))


class FakeRow(object):
    def __init__(self, **fields):
        self.fields = fields

    def items(self):
        return self.fields.items()


class FakeVault(object):
    """Stands in for common.vlt's Database: one lamppost flare, one emitter group (1) with one upward layer."""
    def find(self, cls, key):
        if cls == "light_flares_cg":
            return FakeRow(colour={"X": 1.0, "Y": 0.6, "Z": 0.2, "W": 1.0}, MinSize=0.5, MaxSize=1.0, MinScale=1.0, Maxscale=2.0, Power=1.0,
                           ZBias=0.1, flare_texture=4)
        if cls == "emittergroup" and key == 1:
            return FakeRow(Emitters={"Data": [{"CollectionKey": "smoke"}]})
        if cls == "emitterdata" and key == "smoke":
            return FakeRow(NumParticles=20.0, Life=2.0, Speed=3.0, SpreadAngle=30.0, Size=[0.6, 1.0, 1.4, 1.8], FarClip=200.0,
                           KeyPositions=[0.0, 1.0, 2.0, 3.0], Color1=0x20FF20FF, Color2=0x20FF20FF, Color3=0x20FF20C0,
                           Color4=0x20FF2000)
        return None
