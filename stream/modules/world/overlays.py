"""overlays.py - line layers for the World tab: the lane view and the collision walls, built from the region file and the stream file.

No GUI and no GPU here. Every builder returns a vertex array (common/gfx/world_overlay.LINE, two vertices per line) in the
world frame of the streamed scenery: NFS (x, y up, z) -> (z, -x, y), the mapping of the road and collision exporters.

Barrier links: a collision instance with a group number only counts while the scenery group of that number is enabled, and the
race data enables a group by calling it (BARRIER_SPLINE_<n>, or its hash). barrier_links() ties the three together and names each
group the way the race data calls it (hex when the race data gives hex, else the resolved name), so a barrier is never lost because
a group was not found under the other spelling.
"""
# stream bootstrap: make the shared library folders importable
import pathlib as _pl, sys as _sys
_sys.path[:0] = [str(_pl.Path(__file__).resolve().parents[3])] + [str(_pl.Path(__file__).resolve().parents[3] / _d) for _d in ['common', 'region', 'scenery', 'solids_materials', 'gameplay', 'stream/modules/emitters', 'stream/modules/flares', 'stream/modules/lights', 'stream/modules/materials', 'stream/modules/probes', 'stream/modules/races', 'stream/modules/roads', 'stream/modules/sections', 'stream/modules/texture_anim', 'stream/modules/viewers', 'stream/modules/world_anim', 'stream/modules/zones']]

import math

import numpy as np

from common.gfx.world_overlay import LINE
import road_lanes

FILL_ALPHA = 0.28           # opacity of the solid fill
LANE_LIFT = 0.25            # metres above the road: the lines must not sink into it
CHEVRON_EVERY = 25.0        # metres between direction arrows of a lane

COLLISION_COLOURS = dict(base=(0.2, 0.85, 1.0, 0.9),            # group 0: always there
                         called=(1.0, 0.6, 0.1, 0.95),          # group of a barrier the race data calls
                         uncalled=(1.0, 0.9, 0.2, 0.9),         # a scenery group exists, no race calls it
                         no_group=(1.0, 0.2, 0.2, 0.95))        # grouped, but no scenery group has that number: cannot be switched


def to_world(p):
    """NFS (x, y up, z) -> the streamer's world."""
    return (p[2], -p[0], p[1])


def _rgba(hex_colour, alpha=0.9):
    h = hex_colour.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)) + (alpha,)


def _prims(items, colours, k):
    """[k points each] and the colour of each -> LINE array (k = 2 lines, 3 triangles)."""
    if not items:
        return np.zeros(0, LINE)
    out = np.zeros(k * len(items), LINE)
    out["pos"] = np.array(items, np.float32).reshape(-1, 3)
    out["col"] = np.repeat(np.array(colours, np.float32).reshape(-1, 4), k, axis=0)
    return out


def _lines(segments, colours):
    return _prims(segments, colours, 2)


def _faded(colour):
    return colour[:3] + (FILL_ALPHA,)


# ----------------------------------------------------------------------------------------------------- lanes
def lane_lines(network, decision=False, no_traffic=False, lane_types=None, steps=10):
    return lane_layer(network, decision, no_traffic, lane_types, steps)[0]


def lane_layer(network, decision=False, no_traffic=False, lane_types=None, steps=10, fill=False):
    """(lines, triangles) of the lane view; the triangles (a translucent fill of every lane) only when fill is set. Edges and direction arrows of every lane of a CARP road network. Same rules as the region viewer's lane view:
    lane offsets are lateral metres, positive to the right of the segment direction (road_lanes.py); segments flagged Decision or
    NoTraffic are left out unless asked for; lane_types is None (all) or a set of lane type numbers."""
    segs, cols, tris, tcols = [], [], [], []
    for si, seg in enumerate(network.segments):
        n_nodes = len(network.nodes)
        if not (0 <= int(seg.nodeStart) < n_nodes and 0 <= int(seg.nodeEnd) < n_nodes):
            continue
        flags = int(seg.flags)
        if (flags & road_lanes.FLAG_DECISION and not decision) or (flags & road_lanes.FLAG_NO_TRAFFIC and not no_traffic):
            continue
        raw = road_lanes.segment_curve(network, seg, steps)
        pts = [to_world(p) for p in raw]
        n = len(pts)
        lengths = [0.0]
        for i in range(1, n):
            lengths.append(lengths[-1] + math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]))
        total = lengths[-1]
        if total < 1e-6:
            continue
        rights, last = [], (1.0, 0.0)
        for i in range(n):
            a, b = pts[max(0, i - 1)], pts[min(n - 1, i + 1)]
            dx, dy = b[0] - a[0], b[1] - a[1]
            d = math.hypot(dx, dy)
            last = (dx / d, dy / d) if d > 1e-9 else last
            rights.append((last[1], -last[0]))                      # right of the direction of travel
        for strip in road_lanes.segment_strips(network, seg):
            if lane_types is not None and strip["type"] not in lane_types:
                continue
            colour = _rgba(road_lanes.lane_type_color(strip["type"]))
            left, right, centre = [], [], []
            for i, (p, r) in enumerate(zip(pts, rights)):
                t = lengths[i] / total
                off = strip["a_offset"] + (strip["b_offset"] - strip["a_offset"]) * t
                half = max(0.05, strip["a_width"] + (strip["b_width"] - strip["a_width"]) * t) / 2.0
                z = p[2] + LANE_LIFT
                left.append((p[0] + r[0] * (off - half), p[1] + r[1] * (off - half), z))
                right.append((p[0] + r[0] * (off + half), p[1] + r[1] * (off + half), z))
                centre.append((p[0] + r[0] * off, p[1] + r[1] * off, z, half))
            for edge in (left, right):
                for i in range(n - 1):
                    segs.append((edge[i], edge[i + 1]))
                    cols.append(colour)
            if fill:
                for i in range(n - 1):
                    tris += [(left[i], right[i], left[i + 1]), (right[i], right[i + 1], left[i + 1])]
                    tcols += [_faded(colour)] * 2
            forward = strip["direction"] == "forward"
            count = max(1, int(total // CHEVRON_EVERY))
            for k in range(count):
                target = (k + 0.5) * total / count
                i = max(1, min(n - 1, next((j for j in range(1, n) if lengths[j] >= target), n - 1)))
                span = max(lengths[i] - lengths[i - 1], 1e-9)
                u = (target - lengths[i - 1]) / span
                a, b = centre[i - 1], centre[i]
                tip = tuple(a[c] + (b[c] - a[c]) * u for c in range(3))
                dx, dy = b[0] - a[0], b[1] - a[1]
                d = math.hypot(dx, dy) or 1.0
                dx, dy = (dx / d, dy / d) if forward else (-dx / d, -dy / d)
                size = max(0.6, min(1.2, a[3] + (b[3] - a[3]) * u))
                for side in (1.0, -1.0):                          # the two arms of a chevron, pointing the way the lane runs
                    back = (tip[0] - dx * size + side * dy * size * 0.6, tip[1] - dy * size - side * dx * size * 0.6, tip[2])
                    segs.append((back, tip[:3]))
                    cols.append(colour)
    return _lines(segs, cols), _prims(tris, tcols, 3)


# --------------------------------------------------------------------------------------------- collision walls
def barrier_links(groups, packs, calls):
    """Rows that tie every barrier group together: the collision group number, the scenery group (key, resolved name) and what the
    race data calls it. A group that only one side knows is still a row, with the status that says which side is missing.

    groups: scenery groups of the region file (key, group_number, name); packs: collision packs; calls: race_scan.barrier_calls().
    Status: called (collision + scenery group + race), uncalled (collision + scenery group, no race), no_group (collision group
    number that no scenery group has), no_collision (race calls a scenery group that no collision instance uses),
    missing_group (the race data calls a key that no scenery group has)."""
    by_number = {}
    for pack in packs:
        for ci in pack.instances:
            if ci.group_number:
                row = by_number.setdefault(ci.group_number, dict(instances=0, sections=set()))
                row["instances"] += 1
                row["sections"].add(pack.section_number)
    group_of = {}
    for g in groups:
        group_of.setdefault(g.group_number, g)
    rows, seen = [], set()
    for number in sorted(set(by_number) | set(group_of)):
        g = group_of.get(number)
        use = by_number.get(number)
        key = g.key if g is not None else None
        call = calls.get(key) if key is not None else None
        if g is None and use is None:
            continue
        if key is not None:
            seen.add(key)
        if g is None:
            status = "no_group"
        elif use is None:
            if call is None:
                continue                                         # a scenery group with neither collision nor a race: nothing to link
            status = "no_collision"
        else:
            status = "called" if call is not None else "uncalled"
        resolved = (g.name if g is not None else None) or (call["text"] if call is not None and call["form"] == "name" else "")
        rows.append(_row(number, key, resolved, call, use, status))
    for key, call in sorted(calls.items(), key=lambda kv: kv[1]["text"]):
        if key not in seen:
            rows.append(_row(0, key, call["text"] if call["form"] == "name" else "", call, None, "missing_group"))
    return rows


def _row(number, key, resolved, call, use, status):
    hexkey = "0x%08X" % key if key is not None else ""
    # the race data decides how the group is called: hex when it writes hex, else the resolved name, else the hex as a last resort
    call_as = (call["text"] if call is not None and call["form"] == "name" else hexkey if call is not None else resolved or hexkey)
    return dict(group_number=number, key=hexkey, name=resolved or "", race_form=call["form"] if call is not None else "",
                call_as=call_as, races=len(call["races"]) if call is not None else 0,
                instances=use["instances"] if use else 0, sections=len(use["sections"]) if use else 0, status=status)


def collision_lines(packs, links=None):
    return collision_layer(packs, links)[0]


def collision_layer(packs, links=None, which="base", groups=None, fill=False):
    """(lines, triangles) of the collision walls, every wall a barrier edge stood up between its bottom and top height (four lines;
    two triangles when fill is set).
    which: "base" = the walls of group 0, always there; "groups" = the walls that belong to a barrier group, coloured by the link
    status of the group (called, uncalled, no_group); groups: None = every group, else the set of group numbers to show.
    links: barrier_links() rows (None = grouped walls count as uncalled)."""
    from common.tracks import collision_pack as cp
    status = dict((r["group_number"], r["status"]) for r in (links or ()) if r["group_number"])
    segs, cols, tris, tcols = [], [], [], []
    for pack in packs:
        for ci in pack.instances:
            if (ci.group_number == 0) != (which == "base"):
                continue
            if which == "groups" and groups is not None and ci.group_number not in groups:
                continue
            article = pack.articles.get(ci.instance_id)
            if article is None or not article.edges:
                continue
            if ci.group_number == 0:
                colour = COLLISION_COLOURS["base"]
            else:
                state = status.get(ci.group_number, "uncalled" if links is None else "no_group")
                colour = COLLISION_COLOURS["called" if state == "called" else "no_group" if state == "no_group" else "uncalled"]
            position = cp.true_position(ci)
            for edge in article.edges:
                a = to_world(cp.local_to_world(ci, edge.minimum, position))
                b = to_world(cp.local_to_world(ci, edge.maximum, position))
                lo, hi = min(a[2], b[2]), max(a[2], b[2])
                a0, b0, a1, b1 = (a[0], a[1], lo), (b[0], b[1], lo), (a[0], a[1], hi), (b[0], b[1], hi)
                for line in ((a0, b0), (a1, b1), (a0, a1), (b0, b1)):
                    segs.append(line)
                    cols.append(colour)
                if fill:
                    tris += [(a0, b0, a1), (b0, b1, a1)]
                    tcols += [_faded(colour)] * 2
    return _lines(segs, cols), _prims(tris, tcols, 3)


def write_links_tsv(rows, path):
    header = ["group_number", "key", "name", "race_form", "call_as", "races", "instances", "sections", "status"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("\t".join(header) + "\n")
        for r in rows:
            f.write("\t".join(str(r[h]) for h in header) + "\n")


def summary(rows):
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return ", ".join("%d %s" % (n, k) for k, n in sorted(counts.items())) or "no barrier groups"
