"""race_preview.py - a race of the game's own data shown in the World tab: where it starts, its gates, the route over the game's road
network and the barrier walls it calls. Everything comes from the game files: the races from the attribute bins (or the race scan TSVs),
the roads and the barrier lines from the region file, the walls from the collision packs of the stream file. Nothing BeamNG is used.

No GUI and no GPU here (the World tab holds the window). Command line: race_preview.py <game folder> [--race NAME] writes a route
report of one race or lists the races.

Route: the game's own race route search over the CARP road network (see the comment block above road_curves): directed segment A*, barriers
are the TrackPathBarrier lines whose group hash the race calls (a segment that crosses one is closed), shortcuts are the roads under the race's
shortcut markers (left out unless allowed), waypoints are joined on the segment that runs the way the race goes there.
"""
# stream bootstrap: make the shared library folders importable
import pathlib as _pl, sys as _sys
_sys.path[:0] = [str(_pl.Path(__file__).resolve().parents[3])] + [str(_pl.Path(__file__).resolve().parents[3] / _d) for _d in ['common', 'region', 'stream/modules/races', 'stream/modules/viewers', 'stream/modules/world']]

import csv
import heapq
import math
import os

import numpy as np

import overlays
import road_lanes

SNAP_RADIUS = 40.0                     # nodes within this distance of a waypoint (and facing its way) are start / end candidates
ROUTE_ROLES = ("start", "checkpoint", "corner", "finish")          # the objects the route runs through, in this kind of order
GATE_DEFAULT = (14.0, 6.0)                                         # width, height of a gate without dimensions
COLOURS = dict(start=(0.2, 1.0, 0.3, 0.95), checkpoint=(1.0, 0.9, 0.2, 0.95), finish=(1.0, 1.0, 1.0, 0.95), shortcut=(0.7, 0.4, 1.0, 0.95),
               corner=(0.2, 0.9, 1.0, 0.95), draft=(1.0, 0.3, 0.9, 0.95), route=(1.0, 0.2, 0.2, 1.0), route_shortcuts=(0.2, 1.0, 0.55, 1.0), broken=(1.0, 0.0, 0.0, 0.5))
ROUTE_LIFT = 0.6
ROUTE_SHORTCUT_LIFT = 1.4              # the shortcut trace floats a little higher so both lines show where they coincide


# ------------------------------------------------------------------------------------------------------- loading
def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _read_tsv(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.reader(f, delimiter="\t"))


def _group(headers, rows, key="race"):
    out = {}
    for r in rows:
        d = dict(zip(headers, r))
        out.setdefault(d[key], []).append(d)
    return out


def attach_fields(race_scan, vault, races):
    """race["fields"]: the race record's own fields (LocalizationTag gives the in-game track name). Both loaders go through this."""
    fields = race_scan.race_fields(vault)
    for race in races:
        race["fields"] = fields.get(race["race"], {})


def load_races(game=None, scan_folder=None):
    """dict(races=[row dicts], objects={race: [row dicts in route order]}, barriers={race: [row dicts]}) from the game's attribute
    bins (game folder) or from the race scan files (scan_folder). Row keys are the TSV column names (race_scan.*_HEADER)."""
    import race_scan
    if game:
        rows = {}
        vault = race_scan.Vault.from_game_files(game)
        race_scan.scan(vault, None, lambda *_: None, rows)
        races = [dict(zip(race_scan.RACES_HEADER, r)) for r in rows["races"]]
        attach_fields(race_scan, vault, races)
        positions = record_positions(race_scan, vault)
        objects = _group(race_scan.OBJECTS_HEADER, rows["objects"])
        barriers = _group(race_scan.BARRIERS_HEADER, rows["barriers"])
    else:
        table = lambda name: _read_tsv(os.path.join(scan_folder, name))
        t = table("races.tsv")
        races = [dict(zip(t[0], r)) for r in t[1:]]
        t = table("race_objects.tsv")
        objects = _group(t[0], t[1:])
        t = table("race_barriers.tsv")
        barriers = _group(t[0], t[1:])
    for rows in objects.values():
        rows.sort(key=lambda d: int(d["order"]))
    return dict(races=races, objects=objects, barriers=barriers, positions=positions if game else {})


def race_groups(barrier_rows, links):
    """What the barrier groups a race calls are in the other data: one row per called group with its link row (barrier_links) when there
    is one. A race that gives a hash is shown by the hash (call_as), one that gives a name by the name, so nothing is lost when the
    group name is unknown. Rows: dict(call_as, key, group_number, status)."""
    by_key = dict((r["key"], r) for r in links if r["key"])
    out, seen = [], set()
    for b in barrier_rows:
        key = str(b["group_hash"]).upper().replace("0X", "0x")
        if key in seen:
            continue
        seen.add(key)
        link = by_key.get(key)
        raw = str(b.get("raw") or "")
        call_as = raw.lstrip("*") if raw.lower().lstrip("*").startswith("0x") else (b.get("group_name") or key)
        out.append(dict(call_as=call_as, key=key, group_number=link["group_number"] if link else 0,
                        status=link["status"] if link else "missing_group"))
    return out


def route_points(objects):
    """[(role, name, (x, y, z), (fwd x, fwd y) or None)] of the objects the route runs through, in route order."""
    pts = []
    for o in objects:
        x, y, z = _num(o["x"]), _num(o["y"]), _num(o["z"])
        if o["role"] in ROUTE_ROLES and None not in (x, y, z):
            fx, fy = _num(o.get("fwd_x")), _num(o.get("fwd_y"))
            direction = (fx, fy) if fx is not None and fy is not None and math.hypot(fx, fy) > 1e-6 else None
            pts.append((o["role"], o["name"], (x, y, z), direction))
    return pts


# ------------------------------------------------------------------------------------------------------- names
def load_strings(game_root, log=lambda *_: None):
    """{language: {label hash: text}} of the game's LANGUAGES folder, and a note ('' when fine)."""
    import language_strings
    folder = None
    for name in os.listdir(game_root):
        if name.lower() == "languages":
            folder = os.path.join(game_root, name)
    if folder is None:                                          # the root may be the GLOBAL folder: LANGUAGES sits next to it
        parent = os.path.dirname(os.path.abspath(game_root))
        for name in os.listdir(parent):
            if name.lower() == "languages":
                folder = os.path.join(parent, name)
    if folder is None:
        return {}, "no LANGUAGES folder next to the game files"
    languages, problems = language_strings.load_folder(folder)
    return languages, ("; ".join(problems[:2]) if problems else "")


LABEL_PREFIXES = ("TRACK_NAME_", "TRACKNAME_", "TRACK_NAME", "RACENAME_", "RACE_NAME_", "EVENTNAME_", "EVENT_NAME_", "TRACK_", "RACE_", "EVENT_")


NUMBER_FIELDS = ("localizationtag", "track")          # race record fields that hold the track name number (LocalizationTag: Attribulina, 2_5_3 = 30)


def track_fields(race):
    """[(field, number)] of the race record's whole-number fields that give the track name number: LocalizationTag first (it is what the
    game uses: LocalizationTag 30 = TRACK_NAME_030 = Devil's Creek Pass), then any field with 'track' in its name."""
    found = []
    for key, value in (race.get("fields") or {}).items():
        low = str(key).lower()
        rank = 0 if low == "localizationtag" else 1 if "track" in low else None
        if rank is None or isinstance(value, bool):
            continue
        try:
            number = int(float(value))
        except (TypeError, ValueError):
            continue
        if number == float(value) and 0 <= number < 100000:
            found.append((rank, key, number))
    return [(key, number) for _rank, key, number in sorted(found, key=lambda t: t[0])]


def track_labels(race):
    """The labels a race can have. Carbon names a track TRACK_NAME_<number, 3 digits> (language table: TRACK_NAME_001 = University Way): the
    number is the LocalizationTag of the race record. After those, other spellings built from the event id and from
    the last part of the race id (TRACKNAME_ is what the Most Wanted decomp builds)."""
    out = []
    for _key, number in track_fields(race):
        for label in ("TRACK_NAME_%03d" % number, "TRACK_NAME_%d" % number):
            if label not in out:
                out.append(label)
    ids = []
    for raw in (race.get("event_id"), str(race.get("race", "")).split("/")[-1]):
        text = str(raw or "").strip().replace(".", "_")
        if text and text.lower() != "none" and text not in ids:
            ids.append(text)
    for prefix in LABEL_PREFIXES:
        for i in ids:
            if prefix + i not in out:
                out.append(prefix + i)
    return out


def display_name(race, strings):
    """(name or None, label tried first, hash): the in-game track name of a race from one language's {hash: text} (None without a string)."""
    import language_strings
    labels = track_labels(race)
    for label in labels:
        text = strings.get(language_strings.fe_hash_upper(label)) if strings else None
        if text:
            return text.replace("^", " "), label, language_strings.fe_hash_upper(label)
    first = labels[0] if labels else ""
    return None, first, language_strings.fe_hash_upper(first) if first else 0   # first = the label the game itself builds


# ------------------------------------------------------------------------------------------------------- routing
# This follows the game's own race route search (Most Wanted decomp: WPathFinder.cpp AStarSearch, WRoadNetwork.cpp ResolveBarriers /
# ResolveShortcuts):
#  - the search runs over road SEGMENTS driven in one direction, not over nodes; it never leaves a decision segment into another decision segment
#    and never turns round on the segment it is on; a one-way segment is driven forward only; a step costs the segment length
#  - a barrier is a TrackPathBarrier of the region file: a 2D line with a group hash. The race enables the barriers whose group hash is one of
#    the groups it calls; a segment whose curve crosses an enabled barrier is closed (CrossesBarrier)
#  - shortcuts are decided per race: the road under each shortcut marker of the race becomes shortcut number i and all its segments are shortcut
#    segments; the race route leaves shortcut segments out unless they are allowed. (The flag in the file and the road's shortcut byte, 0xFF on
#    almost every road, are reset by the game when a race loads; they say nothing.)
#  - a waypoint is joined by direction: the segment near it that runs the way the race goes there
def wall_segments(packs, group_numbers):
    """World frame (ax, ay, bx, by, group number, lowest z, highest z) of every collision wall of the given barrier groups (drawing only: the
    game closes roads with the barrier lines, not with these walls)."""
    from common.tracks import collision_pack as cp
    out = []
    for pack in packs:
        for ci in pack.instances:
            if ci.group_number not in group_numbers:
                continue
            article = pack.articles.get(ci.instance_id)
            if article is None:
                continue
            position = cp.true_position(ci)
            for edge in article.edges:
                a = overlays.to_world(cp.local_to_world(ci, edge.minimum, position))
                b = overlays.to_world(cp.local_to_world(ci, edge.maximum, position))
                out.append((a[0], a[1], b[0], b[1], ci.group_number, min(a[2], b[2]), max(a[2], b[2])))
    return out


def road_curves(network, max_pieces=64):
    """[(n, 3) array of world points per segment or None], sampled like the game does (a piece every 10 m, at least 4)."""
    out = []
    for seg in network.segments:
        if not (0 <= seg.nodeStart < len(network.nodes) and 0 <= seg.nodeEnd < len(network.nodes)):
            out.append(None)
            continue
        pieces = int(min(max(math.ceil(max(seg.length, 0) * 0.1), 4), max_pieces))
        out.append(np.array([overlays.to_world(p) for p in road_lanes.segment_curve(network, seg, pieces)], float).reshape(-1, 3))
    return out


def prepare_roads(network, trackpaths):
    """What the router needs of a road network, built once: dict(curves, pieces=(P, Q, owner), barriers=[TrackPathBarrier], lengths, ends, decision,
    oneway, road, incident, mid)."""
    curves = road_curves(network)
    P, Q, owner = [], [], []
    for si, c in enumerate(curves):
        if c is not None and len(c) > 1:
            P.append(c[:-1, :2])
            Q.append(c[1:, :2])
            owner.append(np.full(len(c) - 1, si, int))
    pieces = (np.concatenate(P), np.concatenate(Q), np.concatenate(owner)) if P else (np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0, int))
    n = len(network.segments)
    ends = np.array([(s.nodeStart, s.nodeEnd) for s in network.segments], int).reshape(-1, 2)
    lengths = np.array([float(np.sum(np.linalg.norm(np.diff(c, axis=0), axis=1))) if c is not None and len(c) > 1 else 0.0 for c in curves])
    incident = [[] for _ in network.nodes]
    for si in range(n):
        if curves[si] is not None:
            for node in set(ends[si]):
                incident[int(node)].append(si)
    return dict(curves=curves, pieces=pieces, barriers=list(trackpaths.barriers) if trackpaths else [], lengths=lengths, ends=ends, incident=incident,
                decision=np.array([bool(s.flags & road_lanes.FLAG_DECISION) for s in network.segments]),
                oneway=np.array([bool(s.flags & road_lanes.FLAG_ONE_WAY) for s in network.segments]),
                road=np.array([s.roadID for s in network.segments], int),
                starts=np.array([c[0, :3] if c is not None else (0, 0, 0) for c in curves], float).reshape(-1, 3),
                finishes=np.array([c[-1, :3] if c is not None else (0, 0, 0) for c in curves], float).reshape(-1, 3))


def enabled_barriers(prep, group_keys):
    """[(x0, y0, x1, y1, group hash, player barrier)] of the barriers the race enables: those whose group hash is a called group."""
    keys = set(group_keys)
    return [(b.p0[0], b.p0[1], b.p1[0], b.p1[1], b.group_hash, bool(b.player_barrier)) for b in prep["barriers"] if b.group_hash in keys]


def closed_segments(prep, lines):
    """Segments whose curve crosses one of the barrier lines (the game's CrossesBarrier, 2D)."""
    P, Q, owner = prep["pieces"]
    hit = np.zeros(len(prep["curves"]), bool)
    cross = lambda u, v: u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0]
    for x0, y0, x1, y1, *_rest in lines:
        w0, w1 = np.array([x0, y0]), np.array([x1, y1])
        near = (np.maximum(P[:, 0], Q[:, 0]) >= min(x0, x1)) & (np.minimum(P[:, 0], Q[:, 0]) <= max(x0, x1)) & \
               (np.maximum(P[:, 1], Q[:, 1]) >= min(y0, y1)) & (np.minimum(P[:, 1], Q[:, 1]) <= max(y0, y1))
        idx = np.nonzero(near)[0]
        if not len(idx):
            continue
        d1, d2 = w1 - w0, Q[idx] - P[idx]
        s1, s2 = cross(d1, P[idx] - w0), cross(d1, Q[idx] - w0)
        t1, t2 = cross(d2, w0 - P[idx]), cross(d2, w1 - P[idx])
        hit[owner[idx[(s1 * s2 < 0) & (t1 * t2 < 0)]]] = True
    return set(int(i) for i in np.nonzero(hit)[0])


def segments_near(prep, point, fwd=None, radius=None):
    """[(segment, direction)] of the segments near a point that run the way fwd goes (direction 0 = start to end, 1 = end to start; a one-way
    segment only forward). Without fwd: the nearest segment, both ways. The nearest segment is always the fallback."""
    radius = SNAP_RADIUS if radius is None else radius
    A, B = prep["starts"], prep["finishes"]
    p = np.array(point, float)
    ab = B - A
    denom = np.maximum((ab[:, :2] ** 2).sum(axis=1), 1e-9)
    t = np.clip(((p[:2] - A[:, :2]) * ab[:, :2]).sum(axis=1) / denom, 0.0, 1.0)
    closest = A + ab * t[:, None]
    dist = np.sqrt(((closest - p) ** 2).sum(axis=1))
    valid = np.array([c is not None for c in prep["curves"]])
    dist = np.where(valid, dist, 1e18)
    nearest = int(np.argmin(dist))
    out = []
    if fwd is not None:
        near = np.nonzero(dist <= max(radius, dist[nearest] + 5.0))[0]
        for si in near[np.argsort(dist[near], kind="stable")]:                  # nearest first: callers take the first
            si = int(si)
            vx, vy = ab[si, 0], ab[si, 1]
            length = math.hypot(vx, vy)
            if length < 1e-6:
                continue
            cos = (vx * fwd[0] + vy * fwd[1]) / length
            if cos > 0.3:
                out.append((si, 0))
            elif cos < -0.3 and not prep["oneway"][si]:
                out.append((si, 1))
    if not out:
        out = [(nearest, 0)] + ([] if prep["oneway"][nearest] else [(nearest, 1)])
    return out


def resolve_shortcuts(prep, markers):
    """{road id: shortcut number}: the road under each shortcut marker (WRoadNetwork::ResolveShortcuts). markers: [(xyz, (fwd x, fwd y) or None)]."""
    roads = {}
    for number, (xyz, fwd) in enumerate(markers):
        si = segments_near(prep, xyz, fwd)[0][0]
        road = int(prep["road"][si])
        if road >= 0:
            roads[road] = number
    return roads


class RoadGraph(object):
    """The directed segment graph of one race: closed (crossing an enabled barrier) and, unless allowed, shortcut segments are left out."""

    def __init__(self, prep, closed=(), shortcut_roads=None, allow_shortcuts=False):
        self.prep = prep
        shortcut_roads = shortcut_roads or {}
        self.blocked = set(closed)
        self.shortcut = set()
        if shortcut_roads:
            self.shortcut = set(si for si, road in enumerate(prep["road"]) if int(road) in shortcut_roads)
            if not allow_shortcuts:
                self.blocked |= self.shortcut
        self.skipped = dict(shortcut=len(self.shortcut) if not allow_shortcuts else 0, closed=len(set(closed)))

    def admissible(self, si, direction):
        if si in self.blocked or self.prep["curves"][si] is None:
            return False
        return not (self.prep["oneway"][si] and direction == 1)

    def path(self, starts, goals):
        """[(segment, direction)] from the cheapest start to the first goal reached, or None. States are (segment, direction); the first
        segment costs nothing (the car is already on it), every following one its length."""
        prep = self.prep
        ends, lengths, incident, decision = prep["ends"], prep["lengths"], prep["incident"], prep["decision"]
        goals = set(goals)
        best, came, heap = {}, {}, []
        for st in starts:
            if self.admissible(*st):
                best[st] = 0.0
                heap.append((0.0, st))
        heapq.heapify(heap)
        while heap:
            g, state = heapq.heappop(heap)
            if g > best.get(state, 1e30):
                continue
            if state in goals:
                out = [state]
                while out[-1] in came:
                    out.append(came[out[-1]])
                return out[::-1]
            si, d = state
            node = int(ends[si][1 if d == 0 else 0])
            for sj in incident[node]:
                if sj == si:
                    continue
                if decision[si] and decision[sj]:
                    continue
                a, b = int(ends[sj][0]), int(ends[sj][1])
                if a == b:
                    continue
                e = 0 if a == node else 1
                if not self.admissible(sj, e):
                    continue
                nxt, ng = (sj, e), g + float(lengths[sj])
                if ng < best.get(nxt, 1e30):
                    best[nxt], came[nxt] = ng, state
                    heapq.heappush(heap, (ng, nxt))
        return None

    def curve(self, si, direction):
        c = [tuple(p) for p in self.prep["curves"][si]]
        return c if direction == 0 else c[::-1]


def _trim(points, p, keep_after):
    """The part of a polyline after (keep_after) or before the point on it nearest to p; that point is added as the new end."""
    pts = np.array(points, float)
    if len(pts) < 2:
        return list(points)
    a, b = pts[:-1], pts[1:]
    ab = b - a
    t = np.clip(((np.array(p, float) - a) * ab).sum(axis=1) / np.maximum((ab ** 2).sum(axis=1), 1e-9), 0.0, 1.0)
    q = a + ab * t[:, None]
    i = int(np.argmin(((q - np.array(p, float)) ** 2).sum(axis=1)))
    point = tuple(q[i])
    return [point] + [tuple(x) for x in pts[i + 1:]] if keep_after else [tuple(x) for x in pts[:i + 1]] + [point]


def build_route(graph, waypoints):
    """Route over the graph through the waypoints [(role, name, xyz) or (role, name, xyz, (fwd x, fwd y))]: dict(points=[xyz...] (the line),
    legs=[dict(a, b, length, straight, ok, points)], length). A leg without a road path is drawn straight and marked not ok."""
    pts, legs = [], []
    for i in range(len(waypoints) - 1):
        wa, wb = waypoints[i], waypoints[i + 1]
        (_ra, na, pa), (_rb, nb, pb) = wa[:3], wb[:3]
        leg = [pa]
        used = []
        found = graph.path(segments_near(graph.prep, pa, wa[3] if len(wa) > 3 else None), segments_near(graph.prep, pb, wb[3] if len(wb) > 3 else None))
        if found is None:
            ok = False
        else:
            ok = True
            used = list(found)
            for k, (si, d) in enumerate(found):
                c = graph.curve(si, d)
                if k == 0:
                    c = _trim(c, pa, True)
                if k == len(found) - 1:
                    c = _trim(c, pb, False)
                leg.extend(c)
        leg.append(pb)
        length = sum(math.dist(leg[k], leg[k + 1]) for k in range(len(leg) - 1))
        legs.append(dict(a=na, b=nb, length=length, straight=math.dist(pa, pb), ok=ok, points=leg, segments=used))
        pts.extend(leg)
    return dict(points=pts, legs=legs, length=sum(l["length"] for l in legs))


# ------------------------------------------------------------------------------------------------------- drawing
def load_context(game_root, region_path, stream_path, log=lambda *_: None):
    """Everything a race preview reads, once: dict(data=races/objects/barriers, network, packs, links, groups_note).
    game_root: the game folder (attribute bins); region_path / stream_path: TRACKS/L5RA.BUN and TRACKS/STREAML5RA.BUN."""
    import race_scan
    from common.tracks import carp, collision_pack, scenery
    log("reading the races ...")
    vault = race_scan.Vault.from_game_files(game_root)
    rows = {}
    race_scan.scan(vault, None, lambda *_: None, rows)
    data = dict(races=[dict(zip(race_scan.RACES_HEADER, r)) for r in rows["races"]],
                objects=_group(race_scan.OBJECTS_HEADER, rows["objects"]), barriers=_group(race_scan.BARRIERS_HEADER, rows["barriers"]))
    for objs in data["objects"].values():
        objs.sort(key=lambda d: int(d["order"]))
    calls = race_scan.barrier_calls(vault)
    attach_fields(race_scan, vault, data["races"])
    log("reading the roads ...")
    with open(region_path, "rb") as f:
        raw = f.read()
    offset = carp.find_carp_offset(raw)
    network = carp.load_road_network_from_carp(raw, offset) if offset is not None else None
    if network is None or not network.nodes:
        raise ValueError("no road network in %s" % os.path.basename(region_path))
    groups = scenery.parse_stream_scenery(raw).groups
    from common.tracks import trackpath
    log("preparing the road graph ...")
    roads = prepare_roads(network, trackpath.load_track_paths(raw))
    log("reading the collision walls ...")
    packs = collision_pack.load_collision_packs(stream_path)
    strings, note = load_strings(game_root)
    return dict(data=data, network=network, roads=roads, packs=packs, links=overlays.barrier_links(groups, packs, calls), strings=strings, strings_note=note)


def compute_race(ctx, name, language="English"):
    """One race over the context: dict(race, objects, groups, walls, barrier_lines, route, route_shortcuts, report). barrier_lines = the enabled
    TrackPathBarriers (the lines that close roads); walls = the collision walls of the called groups (drawing)."""
    data = ctx["data"]
    race = next(r for r in data["races"] if r["race"] == name)
    objects = data["objects"].get(name, [])
    groups = race_groups(data["barriers"].get(name, []), ctx["links"])
    numbers = set(g["group_number"] for g in groups if g["group_number"])
    walls = wall_segments(ctx["packs"], numbers)
    prep = ctx["roads"]
    keys = set(int(str(g["key"]), 16) for g in groups if str(g["key"]).lower().startswith("0x"))
    lines = enabled_barriers(prep, keys)
    closed = closed_segments(prep, lines)
    markers = []
    for o in objects:
        if o["role"] == "shortcut":
            x, y, z = _num(o["x"]), _num(o["y"]), _num(o["z"])
            fx, fy = _num(o.get("fwd_x")), _num(o.get("fwd_y"))
            if None not in (x, y, z):
                markers.append(((x, y, z), (fx, fy) if fx is not None and fy is not None and math.hypot(fx, fy) > 1e-6 else None))
    shortcut_roads = resolve_shortcuts(prep, markers)
    graph = RoadGraph(prep, closed, shortcut_roads, False)
    waypoints = route_points(objects)
    route = build_route(graph, waypoints)
    route_shortcuts = shortcut_route(RoadGraph(prep, closed, shortcut_roads, True), waypoints, route)
    info = dict(barrier_lines=len(lines), closed=len(closed), shortcut_markers=len(markers), shortcut_roads=len(shortcut_roads),
                shortcut_segments=len(graph.shortcut), shortcut_route=route_shortcuts)
    return dict(race=race, objects=objects, groups=groups, numbers=numbers, walls=walls, barrier_lines=lines, shortcut_segments=graph.shortcut,
                closed=closed, info=info, route=route, route_shortcuts=route_shortcuts,
                report=report(race, objects, route, groups, ctx.get("strings"), language, ctx.get("strings_note", ""), info))


HARD_ROLES = ("start", "checkpoint", "finish")       # the waypoints the race really has to pass; corners and drafts are hints along the normal route


def shortcut_route(graph, waypoints, route):
    """The race route with shortcuts allowed, laid over the normal one. graph allows shortcut roads; route is the normal route over the same
    waypoints. The vias between checkpoints (corners, drafts) lie on the normal road and would drag a shortcut route back onto it, so the
    search goes from hard waypoint to hard waypoint (start, checkpoints, finish) only; a span takes the shortcut way only when it really uses a
    shortcut road and is shorter than the normal span, otherwise it keeps the normal route. dict like a route, plus saved (metres) and used (spans)."""
    hard = [i for i, w in enumerate(waypoints) if w[0] in HARD_ROLES]
    legs, saved, used = [], 0.0, 0
    for a, b in zip(hard, hard[1:]):
        normal = route["legs"][a:b]
        normal_length = sum(l["length"] for l in normal)
        direct = build_route(graph, [waypoints[a], waypoints[b]])["legs"][0]
        by_shortcut = direct["ok"] and any(si in graph.shortcut for si, _d in direct["segments"]) and direct["length"] < normal_length - 1.0
        if by_shortcut:
            legs.append(dict(direct, shortcut=True))
            saved += normal_length - direct["length"]
            used += 1
        else:
            legs.extend(dict(l, shortcut=False) for l in normal)
    return dict(points=[p for l in legs for p in l["points"]], legs=legs, length=sum(l["length"] for l in legs), saved=saved, used=used,
                spans=max(len(hard) - 1, 0))


def _gate(o, colour, lines, cols, tris, tcols, fill):
    x, y, z = _num(o["x"]), _num(o["y"]), _num(o["z"])
    fx, fy = _num(o.get("fwd_x")), _num(o.get("fwd_y"))
    if fx is None or fy is None:
        fx, fy = 1.0, 0.0
    w = (_num(o.get("dim_x")) or GATE_DEFAULT[0]) / 2.0
    h = _num(o.get("dim_z")) or GATE_DEFAULT[1]
    rx, ry = fy, -fx                                           # across the road: right of the direction of travel
    c = ((x - rx * w, y - ry * w, z), (x + rx * w, y + ry * w, z), (x + rx * w, y + ry * w, z + h), (x - rx * w, y - ry * w, z + h))
    for i in range(4):
        lines.append((c[i], c[(i + 1) % 4]))
        cols.append(colour)
    if fill:
        tris += [(c[0], c[1], c[2]), (c[0], c[2], c[3])]
        tcols += [colour[:3] + (overlays.FILL_ALPHA,)] * 2
    return (x, y, z), (fx, fy)


def race_layer(objects, route=None, fill=False, show_route=True, route_shortcuts=None, show_route_shortcuts=True):
    """(lines, triangles) of a race: start with a heading arrow, gates for checkpoints, finish and shortcuts, poles for corners and
    drafts, and the route line. Heights: an object stands on its z."""
    lines, cols, tris, tcols = [], [], [], []
    for o in objects:
        x, y, z = _num(o["x"]), _num(o["y"]), _num(o["z"])
        if None in (x, y, z):
            continue
        role, colour = o["role"], COLOURS.get(o["role"], COLOURS["corner"])
        if role in ("checkpoint", "finish", "shortcut"):
            _gate(o, colour, lines, cols, tris, tcols, fill)
        else:
            lines.append(((x, y, z), (x, y, z + (8.0 if role == "start" else 4.0))))
            cols.append(colour)
            if role == "start":
                fx, fy = _num(o.get("fwd_x")), _num(o.get("fwd_y"))
                if fx is not None and fy is not None:
                    tip = (x + fx * 12.0, y + fy * 12.0, z + 0.5)
                    lines.append(((x, y, z + 0.5), tip))
                    cols.append(colour)
                    for side in (1.0, -1.0):
                        lines.append((tip, (tip[0] - fx * 3.0 + side * fy * 2.0, tip[1] - fy * 3.0 - side * fx * 2.0, tip[2])))
                        cols.append(colour)
    for trace, show, lift, ok_colour in ((route_shortcuts, show_route_shortcuts, ROUTE_SHORTCUT_LIFT, COLOURS["route_shortcuts"]),
                                         (route, show_route, ROUTE_LIFT, COLOURS["route"])):
        if trace and show:
            for leg in trace["legs"]:
                colour = ok_colour if leg["ok"] else COLOURS["broken"]
                p = leg["points"]
                for i in range(len(p) - 1):
                    lines.append(((p[i][0], p[i][1], p[i][2] + lift), (p[i + 1][0], p[i + 1][1], p[i + 1][2] + lift)))
                    cols.append(colour)
    return overlays._lines(lines, cols), overlays._prims(tris, tcols, 3)


def join_layers(*layers):
    """Concatenate (lines, triangles) pairs."""
    lines = [l for l, _t in layers if l is not None and len(l)]
    tris = [t for _l, t in layers if t is not None and len(t)]
    return (np.concatenate(lines) if lines else np.zeros(0, overlays.LINE), np.concatenate(tris) if tris else np.zeros(0, overlays.LINE))


def report(race, objects, route, groups, strings=None, language="English", strings_note="", info=None):
    """Text of one race: what it is, its objects, the route legs and the barrier groups it calls."""
    out = ["%s  (%s, %s)  length %s  time limit %s  laps %s" % (race["race"], race.get("type"), race.get("region"), race.get("race_length"),
                                                              race.get("time_limit"), race.get("num_laps"))]
    if strings is not None:
        name, label, key = display_name(race, strings.get(language, {}))
        tf = track_fields(race)
        if name:
            out.append("track name (%s): %s  [%s]" % (language, name, label))
        else:
            out.append("track name (%s): not found - %s (%d label spellings tried: %s ...)%s" % (
                language, "the record has no LocalizationTag or track number field" if not tf else "track fields %s" % ", ".join("%s=%s" % kv for kv in tf),
                len(track_labels(race)), label, " (%s)" % strings_note if strings_note else ""))
            plain = race.get("fields") or {}
            if plain:
                out.append("race fields: " + ", ".join("%s=%s" % (k, v) for k, v in sorted(plain.items())))
    counts = {}
    for o in objects:
        counts[o["role"]] = counts.get(o["role"], 0) + 1
    out.append("objects: " + ", ".join("%d %s" % (n, r) for r, n in sorted(counts.items())))
    if info:
        out.append("barriers: %d enabled barrier lines close %d road segments; shortcuts: %d markers on %d roads (%d segments)" %
                   (info["barrier_lines"], info["closed"], info["shortcut_markers"], info["shortcut_roads"], info["shortcut_segments"]))
        sc = info.get("shortcut_route")
        if sc:
            out.append("route with shortcuts: %.0f m, takes a shortcut on %d of %d spans between checkpoints and saves %.0f m" %
                       (sc["length"], sc["used"], sc["spans"], sc["saved"]))
    if route:
        line = "route: %.0f m over %d legs" % (route["length"], len(route["legs"]))
        want = _num(race.get("race_length"))
        if want:
            line += " (the race data says %.0f m, %+.1f%%)" % (want, (route["length"] / want - 1.0) * 100.0)
        detours = sorted((l for l in route["legs"] if l["ok"] and l["length"] > 2.5 * l["straight"] + 300.0), key=lambda l: -l["length"])
        for l in detours[:5]:
            out.append("  detour: %s>%s is %.0f m of road for %.0f m in a straight line" % (l["a"], l["b"], l["length"], l["straight"]))
        bad = [l for l in route["legs"] if not l["ok"]]
        out.append(line + ("" if not bad else " - legs without a road path: " + ", ".join("%s>%s" % (l["a"], l["b"]) for l in bad)))
    out.append("barrier groups called: %d" % len(groups))
    for g in groups:
        out.append("  %s  group %s  %s" % (g["call_as"], g["group_number"] or "-", g["status"]))
    return "\n".join(out)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="List the races of the game, or print the route report of one race.")
    ap.add_argument("game", help="the game folder (reads the attribute bins and, for the route, TRACKS/L5RA.BUN and STREAML5RA.BUN)")
    ap.add_argument("--race", help="race name (exact or part of it)")
    ap.add_argument("--shortcuts", action="store_true", help="allow the roads marked as shortcuts")
    args = ap.parse_args()
    data = load_races(game=args.game)
    if not args.race:
        for r in data["races"]:
            print("%-28s %-10s %s" % (r["race"], r["type"], r["region"]))
        return
    race = next((r for r in data["races"] if args.race == r["race"]), None) or next(r for r in data["races"] if args.race.lower() in r["race"].lower())
    objects = data["objects"].get(race["race"], [])
    print(report(race, objects, None, []))
    print("(the route and the barrier link status need the road network and walls; open the race in the World tab)")


if __name__ == "__main__":
    main()


TRAP_GROUP = "fxgame_speedcam"      # icon type 16 of the game's icon table


def flare_placements(objects, key_of):
    """[(group key, (x, y, z), rotation rows)] for every race object with a ParticleEffect and a FlareSpacing (time bonus checkpoints, finish
    lines): two flares, FlareSpacing to the left and to the right of the gate centre, across the direction of travel (4 m a lane: a spacing of 8
    puts them at the road edges of a four lane road). key_of turns the effect name into the emitter group key."""
    out = []
    identity = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    for o in objects:
        effect = str(o.get("particle_effect") or "")
        x, y, z = _num(o.get("x")), _num(o.get("y")), _num(o.get("z"))
        spacing, fx, fy = _num(o.get("flare_spacing")), _num(o.get("fwd_x")), _num(o.get("fwd_y"))
        if not effect or None in (x, y, z, spacing, fx, fy):
            continue
        n = math.hypot(fx, fy)
        if n < 1e-6 or spacing <= 0:
            continue
        rx, ry = fy / n, -fx / n
        for side in (-1.0, 1.0):
            out.append((key_of(effect), (x + rx * spacing * side, y + ry * spacing * side, z), identity))
    return out


def speed_traps(race, objects, records):
    """([(x, y, z)], source) of a race's speed traps: the records the race record lists in a field named after traps; without such a field, a
    speed trap race's own checkpoints and finish line. records: {record name: (x, y, z)}."""
    found = []
    for key, value in (race.get("fields") or {}).items():
        if "trap" not in str(key).lower():
            continue
        for item in value if isinstance(value, (list, tuple)) else [value]:
            name = item.get("CollectionKey") if isinstance(item, dict) else item
            if isinstance(name, str) and name in records:
                found.append(records[name])
    if found:
        return found, "the race record's trap list"
    if str(race.get("type")) == "speedtraprace":
        for o in objects:
            xyz = (_num(o.get("x")), _num(o.get("y")), _num(o.get("z")))
            if o.get("role") in ("checkpoint", "finish") and None not in xyz:
                found.append(xyz)
        return found, "the checkpoints of the speed trap race"
    return [], ""


def record_positions(race_scan, vault):
    """{record name: (x, y, z)} of every gameplay record with a Position."""
    out = {}
    for _folder, rec in vault.records:
        xyz = race_scan.vec(vault.resolve(rec, "Position")[0])
        if rec.get("Name") and None not in xyz and "" not in xyz:
            out[rec["Name"]] = tuple(float(v) for v in xyz)
    return out
