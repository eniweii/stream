"""The game's section streaming, as data and rules (Carbon; layouts and rules from the Most Wanted decomp, TrackStreamer.cpp and
VisibleSection.cpp, checked against Carbon's L5RA.BUN).

    plan = StreamPlan(region_path)                       # TRACKS/L5RA.BUN
    zone = plan.zone_at(x, y, z, previous)               # the drivable (or depth) section the position is in
    for number in plan.wanted(zone, (x, y)):             # what the game would have loaded there, in load order
        blob = read_section(f, plan.table[number])       # f: TRACKS/STREAML5RA.BUN opened 'rb'

Region chunk 0x34110 is an array of TrackStreamingSection (0x5C bytes), one per section of the stream file: where it is and how big.
Always loaded: Y0, X0, Z0. Then the sections a loading section (0x34155) lists for the zone, else the zone's visible list.
"""
import struct

from ..chunk.find import find_chunks
from . import region as region_reader

SECTION_TABLE, LOADING_SECTIONS = 0x34110, 0x34155
ENTRY_SIZE, LOADING_SIZE = 0x5C, 0x4C
ALWAYS = (2500, 2400, 2600)             # Y0 (textures), X0 (library), Z0


class Entry(object):
    __slots__ = ('number', 'name', 'file_type', 'offset', 'size', 'compressed_size', 'perm_size', 'priority', 'centre', 'radius')


def read_table(data):
    """{section number: Entry} of a region file's bytes."""
    out = {}
    for body, size in find_chunks(data, SECTION_TABLE):
        for off in range(body, body + size - ENTRY_SIZE + 1, ENTRY_SIZE):
            e = Entry()
            e.name = data[off:off + 8].split(b'\0', 1)[0].decode('latin-1')
            e.number = struct.unpack_from('<h', data, off + 8)[0]
            e.file_type, e.offset, e.size, e.compressed_size, e.perm_size, e.priority, x, y, e.radius = struct.unpack_from('<6i3f', data, off + 0x10)
            e.centre = (x, y)
            out[e.number] = e
    return out


def read_loading_sections(data):
    """[(name, [drivable sections], [extra sections])] in file order."""
    out = []
    for body, size in find_chunks(data, LOADING_SECTIONS):
        for off in range(body, body + size - LOADING_SIZE + 1, LOADING_SIZE):
            name = data[off + 8:off + 23].split(b'\0', 1)[0].decode('latin-1')
            nd = struct.unpack_from('<h', data, off + 0x18)[0]
            drivable = list(struct.unpack_from('<16h', data, off + 0x1A))[:max(0, min(nd, 16))]
            ne = struct.unpack_from('<h', data, off + 0x3A)[0]
            extra = list(struct.unpack_from('<8h', data, off + 0x3C))[:max(0, min(ne, 8))]
            out.append((name, drivable, extra))
    return out


def read_section(f, entry):
    """The bytes of one section of the open stream file."""
    f.seek(entry.offset)
    data = f.read(entry.size)
    if len(data) != entry.size:
        raise ValueError("section %d ends after the stream file does: is this the stream file of this region file?" % entry.number)
    return data


def _inside(points, x, y):
    hit = False
    j = len(points) - 1
    for i in range(len(points)):
        (xi, yi), (xj, yj) = points[i], points[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            hit = not hit
        j = i
    return hit


def _distance(points, x, y):
    best = 1e30
    for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1]):
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / length)) if length else 0.0
        best = min(best, (ax + t * dx - x) ** 2 + (ay + t * dy - y) ** 2)
    return best ** 0.5


def _surface_z(tri, x, y):
    """Height of the triangle at (x, y), None outside it."""
    (ax, ay, az), (bx, by, bz), (cx, cy, cz) = tri
    d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if abs(d) < 1e-9:
        return None
    u = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / d
    v = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / d
    w = 1.0 - u - v
    if min(u, v, w) < -1e-4:
        return None
    return u * az + v * bz + w * cz


class StreamPlan(object):
    def __init__(self, region_path, game='carbon'):
        with open(region_path, 'rb') as f:
            data = f.read()
        self.table = read_table(data)
        if not self.table:
            raise ValueError("no section table (chunk 0x34110): pick the region file, TRACKS/L5RA.BUN and the like")
        self.loading = read_loading_sections(data)
        world = region_reader.load_region_file(region_path, game)
        self.lod_offset = world.lod_offset or 40
        self.boundaries = [b for b in world.boundaries if b.ID in world.drivable_section_ids]
        self.by_id = dict((b.ID, b) for b in self.boundaries)
        self.visible = dict((r.ID, list(r.visible_related_chunk_ids)) for r in world.relations)
        self.elevation = {}
        for tri in world.elevation:
            self.elevation.setdefault(tri.hash, []).append(tri.points)
        self.base_of = {}                       # depth section -> its drivable section
        for b in self.boundaries:
            for depth in (b.ID_over, b.unk2):
                if depth:
                    self.base_of[depth] = b.ID

    def _boundary_at(self, x, y, previous):
        prev = self.by_id.get(self.base_of.get(previous, previous))
        if prev is not None and _inside(prev.points, x, y):
            return prev
        for b in self.boundaries:
            if b.boundsMin[0] - .1 <= x <= b.boundsMax[0] + .1 and b.boundsMin[1] - .1 <= y <= b.boundsMax[1] + .1 and _inside(b.points, x, y):
                return b
        if prev is not None:                    # outside every boundary: stay, like the game
            return prev
        return min(self.boundaries, key=lambda b: _distance(b.points, x, y), default=None)

    def zone_at(self, x, y, z=0.0, previous=None):
        b = self._boundary_at(x, y, previous)
        if b is None:
            return None
        best, best_z = b.ID, None
        for depth, name in ((b.ID_over, b.elevationHash), (b.unk2, b.unk3)):
            if not depth or depth not in self.visible:
                continue
            for tri in self.elevation.get(name, ()):
                h = _surface_z(tri, x, y)
                if h is not None and h < z and (best_z is None or h > best_z):
                    best, best_z = depth, h
        return best

    def visible_of(self, zone):
        for _name, drivable, extra in self.loading:
            if zone in drivable:
                out = []
                for d in drivable:
                    out += self.visible.get(d, [])
                for s in extra:
                    out.append(s)
                    if 0 < s % 100 < self.lod_offset and s < 2100:
                        out.append(s + self.lod_offset)
                return out
        return self.visible.get(zone, [])

    def wanted(self, zone, position=None):
        """Section numbers in load order: the always loaded ones, the zone itself, then the rest nearest first."""
        rest = list(self.visible_of(zone))
        if position is not None:
            def far(n):
                e = self.table.get(n)
                if e is None or e.centre == (0.0, 0.0):
                    return 0.0
                return (e.centre[0] - position[0]) ** 2 + (e.centre[1] - position[1]) ** 2
            rest.sort(key=far)
        out, seen = [], set()
        for n in list(ALWAYS) + [zone] + rest:
            if n is None:
                continue
            if n not in self.table and n + self.lod_offset in self.table:
                n += self.lod_offset
            if n in self.table and n not in seen:
                seen.add(n)
                out.append(n)
        return out
