"""Collision proof for the road export: junction stems and General road extensions are tested against the
BASE collision walls (group 0, no barrier groups) and replaced where they run through a wall.

The walls come from base_walls.json, written by nfs_collision_dae_export (window option "Base collision only,
merged" or --base-merged). A wall is a vertical quad on the ground line (ax, az) - (bx, bz) between yBot and
yTop in NFS world coordinates. The road code works in the editor frame (x = NFS z, y = -NFS x, z = NFS y, no
vertical offset yet), so the walls are mapped to that frame once on load: (az, -ax), height unchanged.

A piece of a path is blocked when it crosses a wall, the path height at the crossing lies between the wall's
bottom and top (plus a tolerance, so stacked roads do not block each other) and the crossing angle between path
and wall is at least `min_angle` degrees (a path that only grazes along a barrier is not blocked).

A blocked stem or extension is replaced, in this order, by
    1. a CARP Decision connector at the same node (median type first, then the others) that sets off at the
       road end, ends on a road to join, does not hook and crosses no wall,
    2. the straight extension (extensions only, when the exporter follows connector curves),
    3. nothing: the piece is dropped and logged, a gap is better than a misconnection.
Through roads of a junction cannot be replaced; a crossing there is only reported. Roads that come straight from
the source are never touched.

Only walls that can stop a car count: walls lower than `min_height` metres (kerbs) are ignored.

Joins are softened: a connector runs on `run_on` metres along the road it joins (the Decision connectors of the
game already arrive tangent to the road), and a straight stem or extension that meets the road at a shallow angle
(up to SOFT_MAX_ANGLE degrees, a Y merge) eases onto the road along a Hermite curve over its last `blend` metres
and runs on along the road. A softened piece that would touch a wall or hook keeps its straight form.

Safe zone: a piece must also keep its centre line `safe_zone` metres away from the walls (a car that is steered along
a barrier scrapes it). A piece that is too close is first rerouted over another Decision connector that keeps the
distance, else it is shifted sideways away from the wall: a smooth offset on the wall's far side that is zero at the
arm and on the road to join, so the piece keeps its direction there (the shift changes by at most OFFSET_SLOPE metres
per metre and never exceeds MAX_OFFSET), when that touches no other wall. If neither works it stays as it was.
"""
import json
import math
import os
from collections import defaultdict

from traffic_corridors import _hermite, _max_turn, _overlap_node, _unit

MEDIAN_TYPE = 4              # the Decision connector that runs through the middle of the road (no hooks)
START_REACH = 4.0            # a connector sets off within this distance (m) of the road end
JOIN_REACH = 5.0             # and ends within this distance of the road it joins
JOIN_HEIGHT = 6.0            # height difference (m) allowed between connector end and the road it joins
MAX_HOOK = 120.0             # largest change of direction (degrees) between set-off and arrival
SOFT_MAX_ANGLE = 60.0        # a piece that meets the road at a wider angle (a T) is not softened
SOFT_JOIN_DISTANCE = 1.0     # a node this close to a road counts as the join
MAX_OFFSET = 2.5             # largest sideways shift (m) of a piece to keep clear of a wall
OFFSET_SLOPE = 0.15          # largest change of that shift per metre along the piece (about 8.5 degrees)

_WALL_CACHE = {}


class ProofSettings:
    """overlap: metres past the middle of the road (stems, extensions); min_angle: smallest crossing angle (degrees)
    that blocks; z_tol: height tolerance (m); min_height: walls lower than this are ignored (m); blend: length (m)
    of the soft transition onto a road, 0 = off; run_on: metres a join runs on along the road; safe_zone: smallest
    distance (m) between the centre line of a piece and a wall, 0 = off."""

    def __init__(self, overlap=2.0, min_angle=25.0, z_tol=3.0, min_height=1.0, blend=10.0, run_on=6.0, safe_zone=1.5):
        self.overlap, self.min_angle, self.z_tol = float(overlap), float(min_angle), float(z_tol)
        self.min_height, self.blend, self.run_on = float(min_height), float(blend), float(run_on)
        self.safe_zone = float(safe_zone)


class WallIndex:
    """Base collision walls in the editor frame with a grid for segment queries."""

    def __init__(self, rows, cell=40.0):
        self.cell = cell
        self.walls = []
        self.grid = defaultdict(list)
        for r in rows:
            a, b = (r["az"], -r["ax"]), (r["bz"], -r["bx"])
            index = len(self.walls)
            self.walls.append((a, b, r["yBot"], r["yTop"]))
            for key in self._cells(a, b):
                self.grid[key].append(index)

    def _cells(self, p, q):
        x0, x1 = sorted((p[0], q[0]))
        y0, y1 = sorted((p[1], q[1]))
        c = self.cell
        return [(cx, cy) for cx in range(int(x0 // c), int(x1 // c) + 1) for cy in range(int(y0 // c), int(y1 // c) + 1)]

    def crossings(self, nodes, min_angle=25.0, z_tol=3.0, min_height=0.0):
        """Wall crossings of a polyline of [x, y, z, ...] nodes: (x, y, z, angle in degrees, piece index)."""
        found = []
        for piece, (p, q) in enumerate(zip(nodes[:-1], nodes[1:])):
            dx, dy = q[0] - p[0], q[1] - p[1]
            length = math.hypot(dx, dy)
            if length < 1e-9:
                continue
            seen = set()
            for key in self._cells(p, q):
                seen.update(self.grid.get(key, ()))
            for i in seen:
                a, b, y_bottom, y_top = self.walls[i]
                if y_top - y_bottom < min_height:
                    continue
                ex, ey = b[0] - a[0], b[1] - a[1]
                den = dx * ey - dy * ex
                if abs(den) < 1e-12:
                    continue
                t = ((a[0] - p[0]) * ey - (a[1] - p[1]) * ex) / den
                u = ((a[0] - p[0]) * dy - (a[1] - p[1]) * dx) / den
                if not (0.0 <= t <= 1.0 and 0.0 <= u <= 1.0):
                    continue
                z = p[2] + (q[2] - p[2]) * t
                if not (y_bottom - z_tol <= z <= y_top + z_tol):
                    continue
                angle = math.degrees(math.asin(min(1.0, abs(den) / (length * math.hypot(ex, ey)))))
                if angle >= min_angle:
                    found.append((p[0] + dx * t, p[1] + dy * t, z, angle, piece))
        return found


    def gap(self, point, reach, z_tol=3.0, min_height=0.0):
        """(distance, (x, y) of the closest wall point) from a point to the walls within `reach` metres at its height,
        or (inf, None)."""
        px, py, pz = point[0], point[1], point[2]
        c = self.cell
        seen = set()
        for gx in range(int((px - reach) // c), int((px + reach) // c) + 1):
            for gy in range(int((py - reach) // c), int((py + reach) // c) + 1):
                seen.update(self.grid.get((gx, gy), ()))
        best = (math.inf, None)
        for i in seen:
            a, b, y_bottom, y_top = self.walls[i]
            if y_top - y_bottom < min_height or not (y_bottom - z_tol <= pz <= y_top + z_tol):
                continue
            abx, aby = b[0] - a[0], b[1] - a[1]
            ab2 = abx * abx + aby * aby
            t = 0.0 if ab2 < 1e-12 else max(0.0, min(1.0, ((px - a[0]) * abx + (py - a[1]) * aby) / ab2))
            q = (a[0] + abx * t, a[1] + aby * t)
            d = math.hypot(px - q[0], py - q[1])
            if d < reach and d < best[0]:
                best = (d, q)
        return best


def load_walls(path):
    """WallIndex of a base_walls.json file (cached per file and modification time)."""
    key = (os.path.abspath(path), os.path.getmtime(path))
    if key not in _WALL_CACHE:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)["walls"]
        _WALL_CACHE.clear()
        _WALL_CACHE[key] = WallIndex(rows)
    return _WALL_CACHE[key]


class _RoadIndex:
    """Segments of the roads a piece may join, in a grid; also walks along a road."""

    def __init__(self, roads, cell=40.0):
        self.cell = cell
        self.roads = [r["nodes"] for r in roads]
        self.segments = []                       # (p, q, road index, segment index)
        self.grid = defaultdict(list)
        for ri, nodes in enumerate(self.roads):
            for si, (p, q) in enumerate(zip(nodes[:-1], nodes[1:])):
                index = len(self.segments)
                self.segments.append((p, q, ri, si))
                x0, x1 = sorted((p[0], q[0]))
                y0, y1 = sorted((p[1], q[1]))
                for cx in range(int(x0 // cell), int(x1 // cell) + 1):
                    for cy in range(int(y0 // cell), int(y1 // cell) + 1):
                        self.grid[(cx, cy)].append(index)

    def nearest(self, point, reach=JOIN_REACH, height=JOIN_HEIGHT):
        """Closest road segment within `reach` metres and `height` metres of height difference:
        (distance, segment index, parameter on it) or None."""
        cx, cy, c = point[0], point[1], self.cell
        near = set()
        for gx in range(int((cx - reach) // c), int((cx + reach) // c) + 1):
            for gy in range(int((cy - reach) // c), int((cy + reach) // c) + 1):
                near.update(self.grid.get((gx, gy), ()))
        best = None
        for i in near:
            p, q = self.segments[i][:2]
            abx, aby = q[0] - p[0], q[1] - p[1]
            ab2 = abx * abx + aby * aby
            t = 0.0 if ab2 < 1e-9 else max(0.0, min(1.0, ((cx - p[0]) * abx + (cy - p[1]) * aby) / ab2))
            d = math.hypot(cx - (p[0] + abx * t), cy - (p[1] + aby * t))
            if d <= reach and abs(point[2] - (p[2] + (q[2] - p[2]) * t)) <= height and (best is None or d < best[0]):
                best = (d, i, t)
        return best

    def lies_on(self, point, reach=JOIN_REACH, height=JOIN_HEIGHT):
        return self.nearest(point, reach, height) is not None

    def walk(self, hit, forward, distance):
        """Point [x, y, z] and unit direction `distance` metres along the road of a nearest() hit, forward = in node
        order, else against it. Stops at the end of the road."""
        _d, i, t = hit
        p, q, ri, si = self.segments[i]
        nodes = self.roads[ri]
        pos = [p[k] + (q[k] - p[k]) * t for k in range(3)]
        left = distance
        while True:
            a, b = nodes[si], nodes[si + 1]
            target = b if forward else a
            run = math.hypot(target[0] - pos[0], target[1] - pos[1])
            step = si + 1 if forward else si - 1
            if run >= left or not 0 <= step <= len(nodes) - 2:
                k = min(1.0, left / run) if run > 1e-9 else 0.0
                d = _unit(b[0] - a[0], b[1] - a[1])
                return [pos[j] + (target[j] - pos[j]) * k for j in range(3)], (d if forward else (-d[0], -d[1]))
            left -= run
            pos = [target[0], target[1], target[2]]
            si = step


class _PointIndex:
    """Points in a grid; the distance from a point to the closest of them (exact, rings of cells outward)."""

    MAX_RINGS = 400

    def __init__(self, points, cell=40.0):
        self.cell = cell
        self.grid = defaultdict(list)
        self.count = 0
        for p in points:
            self.grid[(int(p[0] // cell), int(p[1] // cell))].append(p)
            self.count += 1

    def nearest(self, point):
        if not self.count:
            return math.inf
        c = self.cell
        gx, gy = int(point[0] // c), int(point[1] // c)
        best = math.inf
        for ring in range(self.MAX_RINGS):
            for cx in range(gx - ring, gx + ring + 1):
                for cy in range(gy - ring, gy + ring + 1):
                    if max(abs(cx - gx), abs(cy - gy)) != ring:
                        continue
                    for q in self.grid.get((cx, cy), ()):
                        best = min(best, math.hypot(point[0] - q[0], point[1] - q[1]))
            if best <= ring * c:                           # every point in a farther ring is at least ring * c away
                break
        return best


class _ConnectorIndex:
    """The Decision connectors of the game in both directions, in a grid by their set-off point."""

    def __init__(self, corridors, cell=20.0):
        self.cell = cell
        self.entries = []                                  # (priority, key, nodes, forward); corridor order, forward first
        self.grid = defaultdict(list)
        for c in corridors:
            nodes = c.get("nodes") or []
            if not c.get("source_decision") or len(nodes) < 2:
                continue
            priority = 0 if int(c.get("source_type", -1)) == MEDIAN_TYPE else 1
            for forward in (True, False):
                start = nodes[0] if forward else nodes[-1]
                self.grid[(int(start[0] // cell), int(start[1] // cell))].append(len(self.entries))
                self.entries.append((priority, c.get("source_key"), nodes, forward))

    def paths(self, end, reference):
        """Decision connectors that set off at `end` ([x, y, z, ...]) as (priority, distance of its far end to
        `reference`, key, nodes from the end outward). Median connectors come first, then the one that ends closest to
        where the replaced piece was going."""
        gx, gy = int(end[0] // self.cell), int(end[1] // self.cell)       # START_REACH is far below the cell size
        near = sorted({i for dx in (-1, 0, 1) for dy in (-1, 0, 1) for i in self.grid.get((gx + dx, gy + dy), ())})
        out = []
        for i in near:
            priority, key, nodes, forward = self.entries[i]
            first, last = (nodes[0], nodes[-1]) if forward else (nodes[-1], nodes[0])
            if (math.hypot(first[0] - end[0], first[1] - end[1]) <= START_REACH and abs(first[2] - end[2]) <= JOIN_HEIGHT
                    and math.hypot(last[0] - end[0], last[1] - end[1]) > START_REACH):
                away = math.hypot(last[0] - reference[0], last[1] - reference[1])
                out.append((priority, round(away, 1), key, [list(map(float, p)) for p in (nodes if forward else nodes[::-1])]))
        return sorted(out, key=lambda item: item[:3])


def _heading_change(nodes):
    """Angle (degrees) between the way a path sets off and the way it arrives."""
    if len(nodes) < 3:
        return 0.0
    mid = len(nodes) // 2
    u = _unit(nodes[min(1, mid)][0] - nodes[0][0], nodes[min(1, mid)][1] - nodes[0][1])
    v = _unit(nodes[-1][0] - nodes[-2][0], nodes[-1][1] - nodes[-2][1])
    return math.degrees(math.acos(max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1]))))


def _taper(path, width_start, width_end):
    """The path with node widths tapering from width_start to width_end along its length."""
    total = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(path[:-1], path[1:])) or 1.0
    run, out = 0.0, []
    for i, p in enumerate(path):
        if i:
            run += math.hypot(p[0] - path[i - 1][0], p[1] - path[i - 1][1])
        out.append([round(p[0], 4), round(p[1], 4), round(p[2], 4),
                    round(width_start + (width_end - width_start) * run / total, 4)])
    return out


def _hits(walls, nodes, s, min_angle=None):
    return walls.crossings(nodes, s.min_angle if min_angle is None else min_angle, s.z_tol, s.min_height)


def _resample(nodes, step=2.0):
    """The path with a node at least every `step` metres (heights and widths interpolated)."""
    out = [list(map(float, nodes[0]))]
    for a, b in zip(nodes[:-1], nodes[1:]):
        pieces = max(1, int(math.ceil(math.hypot(b[0] - a[0], b[1] - a[1]) / step)))
        for k in range(1, pieces + 1):
            f = k / pieces
            out.append([float(a[j] + (b[j] - a[j]) * f) for j in range(4)])
    return out


def _samples(nodes, walls, s):
    """(gap to the closest wall, point) for a sample every metre of the judged part of the path: from START_REACH
    metres after the attached end to where the last two pieces (on the road to join) begin."""
    pieces = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(nodes[:-1], nodes[1:])]
    stop = sum(pieces) - sum(pieces[-2:])
    run, last = 0.0, None
    for p in _resample(nodes, 1.0):
        if last is not None:
            run += math.hypot(p[0] - last[0], p[1] - last[1])
        last = p
        if START_REACH <= run <= stop:
            yield walls.gap(p, s.safe_zone + 1.0, s.z_tol, s.min_height)[0], p


def _tight(nodes, walls, s):
    """Smallest distance (m) between the centre line and a wall as (gap, x, y) over the judged part of the path (see
    _samples); (inf, 0, 0) when the safe zone is off."""
    best = (math.inf, 0.0, 0.0)
    if s.safe_zone <= 0:
        return best
    for gap, p in _samples(nodes, walls, s):
        if gap < best[0]:
            best = (gap, p[0], p[1])
    return best


def _deficit(nodes, walls, s):
    """How far the judged part of the path lies inside the safe zone, summed over a sample every metre."""
    return sum(max(0.0, s.safe_zone - gap) for gap, _p in _samples(nodes, walls, s)) if s.safe_zone > 0 else 0.0


def _offset_away(path, walls, s):
    """path (attached end first) shifted sideways away from the walls that are closer than the safe zone, or None when
    that does not help or would touch a wall. The shift follows the path's own side (left or right of its direction of
    travel), eases in from zero at both fixed ends (START_REACH metres after the arm, and the last two pieces on the
    road) with a limited slope, and never exceeds MAX_OFFSET, so every node keeps its place along the path and the
    path keeps its direction at both ends."""
    if s.safe_zone <= 0 or len(path) < 4:
        return None
    before = _deficit(path, walls, s)
    pieces = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(path[:-1], path[1:])]
    pts = _resample(path)
    arc = [0.0]
    for a, b in zip(pts[:-1], pts[1:]):
        arc.append(arc[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    stop = arc[-1] - sum(pieces[-2:])
    count = len(pts)
    normals = []
    for i in range(count):
        a, b = pts[max(0, i - 1)], pts[min(count - 1, i + 1)]
        t = _unit(b[0] - a[0], b[1] - a[1])
        normals.append((-t[1], t[0], t))
    def reach(x):                                       # how far the shift may be at distance x from a fixed end
        return 0.015 * x * x if x < 5.0 else 0.375 + 0.15 * (x - 5.0)
    limit = [min(MAX_OFFSET, reach(max(0.0, arc[i] - START_REACH)), reach(max(0.0, stop - arc[i]))) for i in range(count)]
    shift = [0.0] * count
    for _ in range(4):
        moved = False
        for i in range(count):
            if not START_REACH <= arc[i] <= stop:
                continue
            here = (pts[i][0] + normals[i][0] * shift[i], pts[i][1] + normals[i][1] * shift[i], pts[i][2])
            gap, wall = walls.gap(here, s.safe_zone + 1.0, s.z_tol, s.min_height)
            if wall is None or gap >= s.safe_zone:
                continue
            side = normals[i][2][0] * (wall[1] - here[1]) - normals[i][2][1] * (wall[0] - here[0])     # > 0: wall on the left
            if abs(side) < 1e-9:
                continue
            shift[i] += (-1.0 if side > 0 else 1.0) * (s.safe_zone - gap) * 0.8
            moved = True
        if not moved:
            break
        for i in range(count):
            shift[i] = max(-limit[i], min(limit[i], shift[i]))
        for i in range(1, count):                       # a limited slope keeps the direction of travel
            step = OFFSET_SLOPE * (arc[i] - arc[i - 1])
            shift[i] = max(shift[i - 1] - step, min(shift[i - 1] + step, shift[i]))
        for i in range(count - 2, -1, -1):
            step = OFFSET_SLOPE * (arc[i + 1] - arc[i])
            shift[i] = max(shift[i + 1] - step, min(shift[i + 1] + step, shift[i]))
    out = [[round(p[0] + normals[i][0] * shift[i], 4), round(p[1] + normals[i][1] * shift[i], 4), p[2], p[3]]
           for i, p in enumerate(pts)]
    if (_hits(walls, out, s, 0.0) or _deficit(out, walls, s) > before * 0.8
            or _max_turn(out) > _max_turn(path) + 20.0):
        return None
    return out


def _replacement(end, reference, width_start, width_end, connectors, targets, walls, s):
    """(nodes from `end` outward, connector key) of the first wall-free, hook-free Decision connector that ends on a
    road to join, or (None, None). The connector runs on along the road by max(overlap, run_on) metres. A connector that
    also keeps the safe zone wins over one that does not."""
    fallback = (None, None)
    for _priority, _away, key, path in connectors.paths(end, reference):
        if not targets.lies_on(path[-1]):
            continue
        nodes = [list(end[:3]) + [width_start]] + [p for p in path if math.hypot(p[0] - end[0], p[1] - end[1]) > 0.3]
        beyond = _overlap_node(nodes[-2], nodes[-1], max(s.overlap, s.run_on)) if len(nodes) >= 2 else None
        if beyond:
            nodes.append(beyond)
        if len(nodes) < 2 or _heading_change(nodes) > MAX_HOOK or _max_turn(nodes) > 100.0:
            continue
        if _hits(walls, nodes, s):
            continue
        tapered = _taper(nodes, width_start, width_end)
        if _tight(tapered, walls, s)[0] >= s.safe_zone:
            return tapered, key
        if fallback[0] is None:
            fallback = (tapered, key)
    return fallback


def _soften(path, targets, walls, s):
    """path runs from the attached end to the tip on the road. Returns the path with an eased join onto the road and a
    run-on along it, or None when it is not a shallow join, would hook or would touch a wall."""
    if s.blend <= 0 or len(path) < 3:
        return None
    k = min(range(max(0, len(path) - 3), len(path)),
            key=lambda i: (targets.nearest(path[i], SOFT_JOIN_DISTANCE * 3) or (1e9,))[0])
    hit = targets.nearest(path[k], SOFT_JOIN_DISTANCE * 3)
    if hit is None or k < 1:
        return None
    join = path[k]
    # the part of the path before the join, resampled back from it
    back, run, i = [list(join)], 0.0, k
    while i > 0 and run < s.blend:
        a, b = path[i - 1], path[i]
        run += math.hypot(b[0] - a[0], b[1] - a[1])
        back.append(list(a))
        i -= 1
    start = back[-1]
    if run > s.blend and len(back) >= 2:                     # cut the first piece so the blend is exactly `blend` long
        a, b = back[-1], back[-2]
        over = run - s.blend
        piece = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
        start = [a[j] + (b[j] - a[j]) * (over / piece) for j in range(4)]
    approach = _unit(join[0] - path[max(0, k - 2)][0], join[1] - path[max(0, k - 2)][1])
    p, q = targets.segments[hit[1]][:2]
    road = _unit(q[0] - p[0], q[1] - p[1])
    forward = approach[0] * road[0] + approach[1] * road[1] >= 0.0
    alignment = abs(approach[0] * road[0] + approach[1] * road[1])
    if alignment < math.cos(math.radians(SOFT_MAX_ANGLE)):
        return None                                           # a T: stays straight
    end, direction = targets.walk(hit, forward, max(s.run_on, 1.0))
    if i > 0 and start is back[-1]:
        keep = path[:i + 1]
    else:
        keep = path[:i] + [list(start)]
    heading = _unit(path[i + 1][0] - keep[-1][0], path[i + 1][1] - keep[-1][1]) if i + 1 < len(path) else approach
    end_node = [end[0], end[1], end[2], join[3]]
    curve = _hermite(keep[-1], heading, end_node, direction, spacing=2.0)
    new = [list(map(float, p)) for p in keep] + curve
    if _heading_change(new[len(keep) - 1:]) > MAX_HOOK or _hits(walls, new[len(keep) - 1:], s, 0.0):
        return None
    if s.safe_zone > 0 and _tight(new[len(keep) - 1:], walls, s)[0] < min(s.safe_zone, _tight(path, walls, s)[0]):
        return None                                           # the curve would hug a wall closer than the straight piece
    return [[round(v, 4) for v in p] for p in new]


def _is_stem(road):
    return bool(road.get("combined_junction")) and str(road.get("source_key", "")).rsplit(":", 1)[-1].startswith("stem")


def _is_extension(road):
    return "_ext" in str(road.get("id", ""))


def _attached_first(road, anchors):
    """True when the first node is the end attached to the arm / General road (the other end is the tip on the road).
    anchors: a _PointIndex of the ends of the other roads."""
    n = road["nodes"]
    return anchors.nearest(n[0]) <= anchors.nearest(n[-1])


def _proof(roads, corridors, walls, selector, kind, s, straight=None, connectors=None):
    """Shared walk over the roads picked by `selector`. straight: {road id: road} of the straight alternative."""
    report = {"checked": 0, "blocked": 0, "replaced_by_connector": 0, "replaced_by_straight": 0, "dropped": 0,
              "softened": 0, "too_close_rerouted": 0, "too_close_offset": 0, "too_close_kept": 0}
    markers, details, out = [], [], []
    targets = _RoadIndex([r for r in roads if not selector(r)])
    anchors = _PointIndex([p for r in roads if not selector(r) for p in (r["nodes"][0], r["nodes"][-1])])
    connectors = connectors or _ConnectorIndex(corridors)
    for road in roads:
        if not selector(road) or len(road["nodes"]) < 2:
            out.append(road)
            continue
        if kind == "stem" and len(road["nodes"]) < 3:
            out.append(road)               # arms that meet at the middle have no through road to join
            report["skipped_without_through_road"] = report.get("skipped_without_through_road", 0) + 1
            continue
        report["checked"] += 1
        first = _attached_first(road, anchors)
        nodes = [list(map(float, p)) for p in road["nodes"]]
        hits = _hits(walls, nodes, s)
        ordered = nodes if first else nodes[::-1]
        close = _tight(ordered, walls, s)
        if not hits and close[0] < s.safe_zone:
            # no crossing, but inside the safe zone: reroute, else shift sideways away from the wall, else keep
            end, tip = ordered[0], ordered[-1]
            reference = ordered[len(ordered) // 2] if kind == "stem" else tip
            new, key = _replacement(end, reference, end[3], tip[3], connectors, targets, walls, s)
            if new and _tight(new, walls, s)[0] <= close[0] + 0.05:
                new = None                                     # the connector is no better than the piece
            how = f"connector {key}" if new else "offset"
            new = new or _offset_away(ordered, walls, s)
            detail = {"road": road["id"], "kind": kind, "crossings": [{"x": round(close[1], 2), "y": round(close[2], 2),
                                                                       "z": round(end[2], 2), "angle": 0.0}]}
            markers.append({"x": close[1], "y": close[2], "kind": "close", "road": road["id"]})
            if new:
                fixed = dict(road)
                fixed["nodes"] = new if first else new[::-1]
                fixed["width_start"], fixed["width_end"] = fixed["nodes"][0][3], fixed["nodes"][-1][3]
                fixed["collision_proof"] = how
                out.append(fixed)
                report["too_close_rerouted" if how.startswith("connector") else "too_close_offset"] += 1
                detail["action"] = f"inside the safe zone ({close[0]:.2f} m): {how}"
            else:
                out.append(road)
                report["too_close_kept"] += 1
                detail["action"] = f"inside the safe zone ({close[0]:.2f} m): kept, no better route"
            details.append(detail)
            continue
        if not hits:
            soft = _soften(nodes if first else nodes[::-1], targets, walls, s)
            if soft:
                fixed = dict(road)
                fixed["nodes"] = soft if first else soft[::-1]
                fixed["width_start"], fixed["width_end"] = fixed["nodes"][0][3], fixed["nodes"][-1][3]
                fixed["collision_proof"] = "softened join"
                out.append(fixed)
                report["softened"] += 1
            else:
                out.append(road)
            continue
        report["blocked"] += 1
        markers += [{"x": h[0], "y": h[1], "kind": kind, "road": road["id"]} for h in hits]
        detail = {"road": road["id"], "kind": kind,
                  "crossings": [{"x": round(h[0], 2), "y": round(h[1], 2), "z": round(h[2], 2), "angle": round(h[3], 1)}
                                for h in hits]}
        end = nodes[0] if first else nodes[-1]
        tip = nodes[-1] if first else nodes[0]
        reference = nodes[len(nodes) // 2] if kind == "stem" else tip
        new, key = _replacement(end, reference, end[3], tip[3], connectors, targets, walls, s)
        alt = straight.get(road["id"]) if straight else None
        if new:
            shifted = _offset_away(new, walls, s) if _tight(new, walls, s)[0] < s.safe_zone else None
            fixed = dict(road)
            fixed["nodes"] = (shifted or new) if first else (shifted or new)[::-1]
            fixed["collision_proof"] = f"connector {key}"
            action = f"replaced by connector {key}" + (" (shifted off the wall)" if shifted else "")
            report["replaced_by_connector"] += 1
        elif alt and not _hits(walls, alt["nodes"], s):
            fixed = dict(alt)
            fixed["collision_proof"] = "straight"
            action = "replaced by the straight extension"
            report["replaced_by_straight"] += 1
        else:
            report["dropped"] += 1
            detail["action"] = "dropped (no wall-free connection)"
            details.append(detail)
            continue
        fixed["width_start"], fixed["width_end"] = fixed["nodes"][0][3], fixed["nodes"][-1][3]
        out.append(fixed)
        detail["action"] = action
        details.append(detail)
    return out, report, markers, details


def connector_index(corridors):
    """The Decision connectors in a grid; build it once per rebuild and pass it to both proof functions."""
    return _ConnectorIndex(corridors)


def proof_junction_roads(roads, corridors, walls, settings, connectors=None):
    """Proof the stems of resolve_junctions() (and soften their joins). Returns (roads, report, markers, details).
    Through roads that cross a wall are only counted in report["through_roads_crossing"]; their crossings are in
    markers."""
    out, report, markers, details = _proof(roads, corridors, walls, _is_stem, "stem", settings, connectors=connectors)
    report["through_roads_crossing"] = 0
    for r in roads:
        if r.get("combined_junction") and not _is_stem(r):
            hits = _hits(walls, r["nodes"], settings)
            if hits:
                report["through_roads_crossing"] += 1
                markers += [{"x": h[0], "y": h[1], "kind": "through", "road": r["id"]} for h in hits]
    return out, report, markers, details


def proof_extensions(roads, corridors, walls, settings, straight_roads=None, connectors=None):
    """Proof the General road extensions of extend_general_roads() (and soften their joins). straight_roads: the roads
    of a run without connector curves (their extensions are the straight alternative)."""
    straight = {r["id"]: r for r in (straight_roads or []) if _is_extension(r)}
    return _proof(roads, corridors, walls, _is_extension, "extension", settings, straight, connectors)


class _NoWalls:
    """Stand-in when no wall file is loaded: nothing blocks, joins are still softened."""

    def crossings(self, *_args, **_kwargs):
        return []

    def gap(self, *_args, **_kwargs):
        return math.inf, None


NO_WALLS = _NoWalls()
