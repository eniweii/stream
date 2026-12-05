"""Node links: connect the exported roads the way the bare CARP nodes connect.

The decision connectors of a junction carry the links between its roads, but exported as lane geometry they make
a tangle that BeamNG's autoJunction cannot use. Here every decision segment is only a *link between its two nodes*:
a straight DecalRoad with soft ends. Per junction (cluster of nodes joined by decision segments) the links are
thinned with a greedy spanner, so a T keeps both of its sides and a Y keeps its two branches, while a link that the
other kept links already replace within `ratio` is left out. A link that turns sharply at either end (a bar across roads
that merge) is only made where no smoother link joins its two nodes, so three roads merging into one give a Y. A link
through a base collision wall, or one that belongs to a NoTraffic segment, is never made.

The function works on the final export roads (after merging, thinning and width scaling), in the same frame as the
rest of the export: BeamNG X/Y and the NFS height without the vertical offset.
"""
from __future__ import annotations

import heapq
import math

from traffic_corridors import FLAG_DECISION, FLAG_NO_TRAFFIC, beamng_transform, segment_flags

LINK_WIDTH = 3.0          # node width of a link (m)
SOFT_MIN_LENGTH = 12.0    # shorter links stay straight
SOFT_MAX_TURN = 70.0      # an arm that points this far away from the link is not followed (degrees)
TURN_WEIGHT = 1.5         # how much a turn costs against length when links are ranked
END_CLEAR = 6.0           # a wall crossing this close to either end of a link is the wall the node sits on, not one in the way
SNAP_RADIUS = 4.0         # a link end this close to the end of an exported road is moved onto it (m)
SNAP_HEIGHT = 3.0         # and only when it is on the same level (m)
SHARP_TURN = 75.0         # a link that turns more than this at either end (degrees) only joins what no smoother link joins
BOWED_EXTENSION = 1.12    # General road extension pieces longer than this times their chord are straightened


def _unit(a, b):
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    return ((b[0] - a[0]) / length, (b[1] - a[1]) / length) if length > 1e-9 else (0.0, 0.0)


def _angle(u, v):
    return math.acos(max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1])))


def _node_points(network):
    """BeamNG plane position and NFS height of every CARP node (no vertical offset)."""
    plane, height = [], []
    for node in network.nodes:
        x, y, z = beamng_transform(node.position, 0.0)
        plane.append((x, y))
        height.append(z)
    return plane, height


def _arms(network, plane):
    """Outward unit vectors of the non-decision road segments at every node."""
    arms = {}
    for segment in network.segments:
        if segment_flags(segment) & FLAG_DECISION:
            continue
        a, b = segment.nodeStart, segment.nodeEnd
        arms.setdefault(a, []).append(_unit(plane[a], plane[b]))
        arms.setdefault(b, []).append(_unit(plane[b], plane[a]))
    return arms


def _clusters(network):
    """Node -> cluster id, clusters being the nodes joined by decision segments."""
    parent = list(range(len(network.nodes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for segment in network.segments:
        if segment_flags(segment) & FLAG_DECISION:
            parent[find(segment.nodeStart)] = find(segment.nodeEnd)
    return [find(i) for i in range(len(network.nodes))]


def _turns(plane, arms, a, b):
    """(total turn, sharpest end) in radians of the better way of travelling a -> b or b -> a: arrive along an arm,
    follow the link, leave along an arm."""
    link = _unit(plane[a], plane[b])
    best = None
    for u, v, direction in ((a, b, link), (b, a, (-link[0], -link[1]))):
        arrive = min((_angle((-w[0], -w[1]), direction) for w in arms.get(u, ())), default=0.0)
        leave = min((_angle(direction, w) for w in arms.get(v, ())), default=0.0)
        if best is None or arrive + leave < best[0]:
            best = (arrive + leave, max(arrive, leave))
    return best


def _link_nodes(plane, height, arms, a, b):
    """[x, y, z, width] nodes of the link a -> b: straight, or a short curve that follows the arms at both ends."""
    pa, pb = plane[a], plane[b]
    start = [pa[0], pa[1], height[a], LINK_WIDTH]
    end = [pb[0], pb[1], height[b], LINK_WIDTH]
    length = math.hypot(pb[0] - pa[0], pb[1] - pa[1])
    if length <= SOFT_MIN_LENGTH:
        return [start, end]
    chord = _unit(pa, pb)
    limit = math.radians(SOFT_MAX_TURN)
    arrive = min(((_angle((-w[0], -w[1]), chord), (-w[0], -w[1])) for w in arms.get(a, ())), default=(None, chord))[1]
    leave = min(((_angle(chord, w), w) for w in arms.get(b, ())), default=(None, chord))[1]
    if _angle(arrive, chord) > limit:
        arrive = chord
    if _angle(leave, chord) > limit:
        leave = chord
    nodes = []
    for k in range(7):
        t = k / 6
        h00, h10 = 2 * t ** 3 - 3 * t ** 2 + 1, t ** 3 - 2 * t ** 2 + t
        h01, h11 = -2 * t ** 3 + 3 * t ** 2, t ** 3 - t ** 2
        x = h00 * pa[0] + h10 * arrive[0] * length * 0.5 + h01 * pb[0] + h11 * leave[0] * length * 0.5
        y = h00 * pa[1] + h10 * arrive[1] * length * 0.5 + h01 * pb[1] + h11 * leave[1] * length * 0.5
        nodes.append([x, y, height[a] + (height[b] - height[a]) * t, LINK_WIDTH])
    return nodes


def _free(walls, settings, nodes):
    """True when no base wall stands in the way of the link, apart from the wall a node sits on (the median or the edge
    the road starts at, END_CLEAR from either end)."""
    first, last = nodes[0], nodes[-1]
    for crossing in walls.crossings(nodes, min_angle=settings.min_angle, z_tol=settings.z_tol, min_height=settings.min_height):
        if min(math.hypot(crossing[0] - first[0], crossing[1] - first[1]),
               math.hypot(crossing[0] - last[0], crossing[1] - last[1])) > END_CLEAR:
            return False
    return True


def _join_the_rest(kept, sharp):
    """Sharp links are only added where the kept links leave their two nodes apart (shortest first)."""
    parent = {}

    def find(i):
        parent.setdefault(i, i)
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for _index, a, b in kept:
        parent[find(a)] = find(b)
    added = []
    for _weight, index, a, b in sorted(sharp):
        if find(a) != find(b):
            parent[find(a)] = find(b)
            added.append((index, a, b))
    return added


def _spanner(candidates, ratio):
    """Greedy spanner: take the links shortest first, keep one only when the kept links give no route to it within ratio."""
    adjacent = {}
    kept = []

    def route(a, b, cap):
        best = {a: 0.0}
        heap = [(0.0, a)]
        while heap:
            d, u = heapq.heappop(heap)
            if u == b:
                return d
            if d > best[u] or d > cap:
                continue
            for v, w in adjacent.get(u, ()):
                nd = d + w
                if nd < best.get(v, math.inf):
                    best[v] = nd
                    heapq.heappush(heap, (nd, v))
        return math.inf

    for weight, index, a, b in sorted(candidates):
        if route(a, b, ratio * weight) > ratio * weight:
            adjacent.setdefault(a, []).append((b, weight))
            adjacent.setdefault(b, []).append((a, weight))
            kept.append((index, a, b))
    return kept


def straighten_general_extensions(roads, walls, settings):
    """A General road extension that bows (path much longer than its chord) becomes the straight chord when that is inside
    the walls, otherwise it is dropped. Returns (roads, {"straightened", "dropped"})."""
    out = []
    report = {"straightened": 0, "dropped": 0}
    for road in roads:
        nodes = road.get("nodes") or []
        if "_ext" in str(road.get("id", "")) and set(road.get("source_types") or ()) == {10} and len(nodes) > 2:
            path = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(nodes[:-1], nodes[1:]))
            chord = math.hypot(nodes[-1][0] - nodes[0][0], nodes[-1][1] - nodes[0][1])
            if chord > 1.0 and path / chord > BOWED_EXTENSION:
                if _free(walls, settings, [nodes[0], nodes[-1]]):
                    road = dict(road)
                    road["nodes"] = [nodes[0], nodes[-1]]
                    report["straightened"] += 1
                elif path / chord > 1.3:
                    report["dropped"] += 1
                    continue
        out.append(road)
    return out, report


def _snap_to_road_ends(links, roads):
    """The exported roads end a lane offset away from the CARP node while a link ends on the node itself, which can leave the two
    just outside the distance BeamNG merges nodes at. A link end within SNAP_RADIUS of a road end moves onto that end, so
    the nodes merge. Returns the number of ends moved."""
    cell = 10.0
    grid = {}
    for road in roads:
        for end in (road["nodes"][0], road["nodes"][-1]):
            grid.setdefault((int(end[0] // cell), int(end[1] // cell)), []).append(end)
    moved = 0
    for link in links:
        for index in (0, -1):
            node = link["nodes"][index]
            best = None
            for ix in range(int(node[0] // cell) - 1, int(node[0] // cell) + 2):
                for iy in range(int(node[1] // cell) - 1, int(node[1] // cell) + 2):
                    for end in grid.get((ix, iy), ()):
                        distance = math.hypot(end[0] - node[0], end[1] - node[1])
                        if distance <= SNAP_RADIUS and abs(end[2] - node[2]) <= SNAP_HEIGHT and (best is None or distance < best[0]):
                            best = (distance, end)
            if best is not None and best[0] > 0.15:
                node[:3] = best[1][:3]
                node[3] = max(node[3], best[1][3])
                moved += 1
    return moved


def add_node_links(network, roads, walls, settings, ratio=1.5):
    """Add the node links of the decision segments to the export roads. Returns (roads, report)."""
    plane, height = _node_points(network)
    arms = _arms(network, plane)
    cluster = _clusters(network)
    report = {"decision_segments": 0, "no_traffic": 0, "through_wall": 0, "links": 0, "redundant": 0, "sharp_links_left_out": 0, "ends_snapped": 0}
    by_cluster = {}
    for index, segment in enumerate(network.segments):
        flags = segment_flags(segment)
        if not flags & FLAG_DECISION:
            continue
        report["decision_segments"] += 1
        if flags & FLAG_NO_TRAFFIC:
            report["no_traffic"] += 1
            continue
        a, b = segment.nodeStart, segment.nodeEnd
        if not _free(walls, settings, [[plane[a][0], plane[a][1], height[a]], [plane[b][0], plane[b][1], height[b]]]):
            report["through_wall"] += 1
            continue
        length = math.hypot(plane[b][0] - plane[a][0], plane[b][1] - plane[a][1])
        total, sharpest = _turns(plane, arms, a, b)
        weight = length * (1.0 + TURN_WEIGHT * total / math.pi)
        by_cluster.setdefault(cluster[a], ([], []))[1 if sharpest > math.radians(SHARP_TURN) else 0].append((weight, index, a, b))
    links = []
    for smooth, sharp in by_cluster.values():
        kept = _spanner(smooth, ratio)
        report["redundant"] += len(smooth) - len(kept)
        extra = _join_the_rest(kept, sharp)
        report["sharp_links_left_out"] += len(sharp) - len(extra)
        kept = kept + extra
        for index, a, b in kept:
            nodes = _link_nodes(plane, height, arms, a, b)
            if len(nodes) > 2 and not _free(walls, settings, nodes):
                nodes = [nodes[0], nodes[-1]]     # the curve met a wall: the straight link is inside the walls already
            links.append({"id": f"node_link_{index}", "source_key": f"segment:{index}", "source_segment_indices": [index],
                          "segment_index": index, "node_start": a, "node_end": b, "classification": "Node link",
                          "drivability": 1.0, "one_way": False, "auto_junction": True, "auto_lanes": False,
                          "lanes_left": 1, "lanes_right": 1, "over_objects": False, "source_decision": True,
                          "source_no_traffic": False, "export": True, "nodes": nodes})
    report["ends_snapped"] = _snap_to_road_ends(links, roads)
    report["links"] = len(links)
    return roads + links, report
