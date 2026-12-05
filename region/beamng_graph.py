"""Offline copy of how BeamNG builds and searches its navgraph from DecalRoads.

Ported from the game's map.lua (loadJsonDecalMap -> mergeOverlappingNodes ->
resolveTJunctions -> resolveXJunctions -> mergeOverlappingNodes) and
graphpath.lua (Dijkstra on edge length times a one-way coefficient).

Differences from the game, kept on purpose:
  * roads are used as exported (already thinned), no spline subdivision
  * mergeNodesToLines is not ported yet
  * the terrain drivability factor is taken as 1

Input roads are the exporter's road dicts: nodes = [[x, y, z, width], ...],
drivability, lanes_left, lanes_right.  Coordinates are BeamNG space.
"""
from __future__ import annotations

import heapq
import math
from collections import defaultdict

CELL = 40.0


def _d3(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def closest_line_points(p1, p2, p3, p4):
    """xnorm on segment p1-p2 and on p3-p4 of the closest points of the two infinite lines."""
    d1, d2, r = _sub(p2, p1), _sub(p4, p3), _sub(p1, p3)
    a, e, b = _dot(d1, d1), _dot(d2, d2), _dot(d1, d2)
    c, f = _dot(d1, r), _dot(d2, r)
    den = a * e - b * b
    if den < 1e-12 or a < 1e-12 or e < 1e-12:
        return None, None
    s = (b * f - c * e) / den
    t = (a * f - b * c) / den
    return s, t


def point_seg_xnorm(p, a, b):
    ab = _sub(b, a)
    l2 = _dot(ab, ab)
    if l2 < 1e-12:
        return 0.0
    return _dot(_sub(p, a), ab) / l2


def point_line_dist(p, a, b):
    t = point_seg_xnorm(p, a, b)
    q = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)
    return _d3(p, q), t, q


class Graph:
    def __init__(self):
        self.pos = {}       # node -> (x, y, z)
        self.rad = {}       # node -> radius
        self.adj = defaultdict(dict)   # node -> {node: edge}
        self.merged_into = {}
        self._autoid = 0

    # ---------------------------------------------------------------- build
    def add_road(self, rid, nodes, drivability, lanes_left, lanes_right):
        if drivability is None or drivability <= 0 or len(nodes) < 2:
            return
        # lanes string: '-' lanes drive against the node order, '+' with it
        one_way, flip = False, False
        if lanes_left == 0 or lanes_right == 0:
            one_way = True
            flip = lanes_right == 0
        ids = []
        for i, n in enumerate(nodes):
            nid = "%s#%d" % (rid, i)
            self.pos[nid] = (float(n[0]), float(n[1]), float(n[2]))
            self.rad[nid] = float(n[3]) * 0.5
            ids.append(nid)
        for a, b in zip(ids, ids[1:]):
            e = {"drv": float(drivability), "oneway": None}
            if one_way:
                e["oneway"] = (b, a) if flip else (a, b)
            self.adj[a][b] = e
            self.adj[b][a] = e

    def _merge(self, group):
        keep = group[0]
        n = len(group)
        pos = [sum(self.pos[g][i] for g in group) / n for i in range(3)]
        rad = sum(self.rad[g] for g in group) / n
        for other in group[1:]:
            for m, e in list(self.adj[other].items()):
                self.adj[m].pop(other, None)
                if m == keep or m in group:
                    continue
                if m in self.adj[keep]:
                    continue  # keep the first edge between the pair
                if e["oneway"] is not None:
                    e["oneway"] = tuple(keep if x == other else x for x in e["oneway"])
                self.adj[keep][m] = e
                self.adj[m][keep] = e
            self.adj.pop(other, None)
            self.pos.pop(other)
            self.rad.pop(other)
            self.merged_into[other] = keep
        self.adj[keep] = {m: e for m, e in self.adj[keep].items() if m not in group}
        self.pos[keep] = tuple(pos)
        self.rad[keep] = rad

    def _grid(self):
        g = defaultdict(list)
        for k, p in self.pos.items():
            g[(int(p[0] // CELL), int(p[1] // CELL))].append(k)
        return g

    def merge_overlapping(self, end_only=False):
        grid = self._grid()
        parent = {}

        def find(x):
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        endn = {k for k in self.pos if len(self.adj[k]) <= 1}
        for k, p in self.pos.items():
            if end_only and k not in endn:
                continue
            r = self.rad[k]
            span = int(max(r, 1.0) // CELL) + 1
            cx, cy = int(p[0] // CELL), int(p[1] // CELL)
            for ix in range(cx - span - 1, cx + span + 2):
                for iy in range(cy - span - 1, cy + span + 2):
                    for m in grid.get((ix, iy), ()):
                        if m <= k or (end_only and m not in endn):
                            continue
                        d = _d3(p, self.pos[m])
                        if end_only:
                            ok = d < 0.1 and abs(r - self.rad[m]) < 0.1
                        else:
                            ok = d < max(r, self.rad[m])
                        if ok:
                            ra, rb = find(k), find(m)
                            if ra != rb:
                                parent[rb] = ra
        groups = defaultdict(list)
        for k in list(parent):
            groups[find(k)].append(k)
        for grp in groups.values():
            if len(grp) > 1:
                self._merge(sorted(grp))
        return sum(len(g) - 1 for g in groups.values() if len(g) > 1)

    def _edges(self):
        out = []
        for a, nb in self.adj.items():
            for b, e in nb.items():
                if a < b:
                    out.append((a, b, e))
        return out

    def _edge_grid(self, edges):
        g = defaultdict(list)
        for i, (a, b, e) in enumerate(edges):
            pa, pb = self.pos[a], self.pos[b]
            r = max(self.rad[a], self.rad[b])
            x0, x1 = sorted((pa[0], pb[0]))
            y0, y1 = sorted((pa[1], pb[1]))
            for ix in range(int((x0 - r) // CELL), int((x1 + r) // CELL) + 1):
                for iy in range(int((y0 - r) // CELL), int((y1 + r) // CELL) + 1):
                    g[(ix, iy)].append(i)
        return g

    def _split_edge(self, a, b, splits):
        """splits: [(xnorm, node_id)] on edge a-b; node ids may be new names."""
        e = self.adj[a].pop(b)
        self.adj[b].pop(a)
        pa, pb, ra, rb = self.pos[a], self.pos[b], self.rad[a], self.rad[b]
        chain = [a]
        for xn, name in sorted(splits):
            p = tuple(pa[i] + (pb[i] - pa[i]) * xn for i in range(3))
            r = ra + (rb - ra) * xn
            if name not in self.pos:
                self.pos[name] = p
                self.rad[name] = r
            else:
                self.pos[name] = tuple((self.pos[name][i] + p[i]) * 0.5 for i in range(3))
                self.rad[name] = (self.rad[name] + r) * 0.5
            chain.append(name)
        chain.append(b)
        oneway = e["oneway"]
        for u, v in zip(chain, chain[1:]):
            if u == v:
                continue
            ne = {"drv": e["drv"], "oneway": None}
            if oneway is not None:
                ne["oneway"] = (u, v) if oneway == (a, b) else (v, u)
            self.adj[u][v] = ne
            self.adj[v][u] = ne

    def resolve_t_junctions(self):
        edges = self._edges()
        grid = self._edge_grid(edges)
        splits = defaultdict(list)
        links = []
        for i, (a, b, e) in enumerate(edges):
            for n1, n2 in ((a, b), (b, a)):
                if len(self.adj[n1]) != 1:
                    continue
                p1, p2, r1 = self.pos[n1], self.pos[n2], self.rad[n1]
                cx, cy = int(p1[0] // CELL), int(p1[1] // CELL)
                span = int(r1 // CELL) + 1
                best, bxn, bt = None, -1e18, None
                seen = set()
                for ix in range(cx - span, cx + span + 1):
                    for iy in range(cy - span, cy + span + 1):
                        for j in grid.get((ix, iy), ()):
                            if j in seen:
                                continue
                            seen.add(j)
                            c, d, _ = edges[j]
                            if n1 in (c, d) or n2 in (c, d):
                                continue
                            s, t = closest_line_points(p1, p2, self.pos[c], self.pos[d])
                            if s is None:
                                continue
                            if 0 <= t <= 1 and s <= 0 and s > bxn:
                                best, bxn, bt = j, s, t
                if best is None:
                    continue
                c, d, _ = edges[best]
                pc, pd = self.pos[c], self.pos[d]
                rp = self.rad[c] + (self.rad[d] - self.rad[c]) * bt
                dist, _, q = point_line_dist(p1, pc, pd)
                horiz = math.hypot(q[0] - p1[0], q[1] - p1[1])
                if dist ** 2 < (rp + r1) ** 2 * ((horiz / max(dist, 1e-9)) ** 2):
                    splits[best].append((bt, ("tj#%s" % n1)))
                    links.append((n1, "tj#%s" % n1))
        for j, sp in splits.items():
            c, d, _ = edges[j]
            if d in self.adj.get(c, {}):
                self._split_edge(c, d, sp)
        for n1, name in links:
            if name in self.pos and n1 in self.pos:
                e = {"drv": 1.0, "oneway": None}
                if self.adj[n1]:
                    e["drv"] = next(iter(self.adj[n1].values()))["drv"]
                self.adj[n1][name] = e
                self.adj[name][n1] = e
        return len(links)

    def merge_nodes_to_lines(self):
        """mergeNodesToLines: a node close to the side of another road's edge splits that edge;
        the following overlap merge then joins the node to the new point."""
        edges = self._edges()
        grid = self._edge_grid(edges)
        to_merge = {}
        for nid, p in self.pos.items():
            r = self.rad[nid]
            cx, cy = int(p[0] // CELL), int(p[1] // CELL)
            span = int(r // CELL) + 1
            best = None
            seen = set()
            for ix in range(cx - span, cx + span + 1):
                for iy in range(cy - span, cy + span + 1):
                    for j in grid.get((ix, iy), ()):
                        if j in seen:
                            continue
                        seen.add(j)
                        a, b, _ = edges[j]
                        if nid in (a, b):
                            continue
                        pa, pb = self.pos[a], self.pos[b]
                        xn = point_seg_xnorm(p, pa, pb)
                        if not (0 < xn < 1):
                            continue
                        q = tuple(pa[k] + (pb[k] - pa[k]) * xn for k in range(3))
                        rp = self.rad[a] + (self.rad[b] - self.rad[a]) * xn
                        d2 = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2
                        lim = min(rp, r) ** 2
                        if d2 < lim and (best is None or d2 < best[0]):
                            best = (d2, j, xn)
            if best:
                to_merge[nid] = (best[1], best[2])
        splits = defaultdict(list)
        for nid, (j, xn) in to_merge.items():
            splits[j].append((xn, "ml#%s" % nid))
        for j, sp in splits.items():
            a, b, _ = edges[j]
            if b in self.adj.get(a, {}):
                self._split_edge(a, b, sp)
        return len(to_merge)

    def resolve_x_junctions(self):
        edges = self._edges()
        grid = self._edge_grid(edges)
        splits = defaultdict(list)
        count = 0
        for i, (a, b, e) in enumerate(edges):
            pa, pb = self.pos[a], self.pos[b]
            cand = set()
            x0, x1 = sorted((pa[0], pb[0]))
            y0, y1 = sorted((pa[1], pb[1]))
            for ix in range(int(x0 // CELL), int(x1 // CELL) + 1):
                for iy in range(int(y0 // CELL), int(y1 // CELL) + 1):
                    cand.update(grid.get((ix, iy), ()))
            for j in cand:
                if j <= i:
                    continue
                c, d, _ = edges[j]
                if len({a, b, c, d}) < 4:
                    continue
                s, t = closest_line_points(pa, pb, self.pos[c], self.pos[d])
                if s is None or not (0 < s < 1 and 0 < t < 1):
                    continue
                t1 = tuple(pa[k] + (pb[k] - pa[k]) * s for k in range(3))
                t2 = tuple(self.pos[c][k] + (self.pos[d][k] - self.pos[c][k]) * t for k in range(3))
                r1 = self.rad[a] + (self.rad[b] - self.rad[a]) * s
                r2 = self.rad[c] + (self.rad[d] - self.rad[c]) * t
                if _d3(t1, t2) ** 2 < (min(r1, r2) * 0.5) ** 2:
                    self._autoid += 1
                    name = "autojunction_%d" % self._autoid
                    splits[i].append((s, name))
                    splits[j].append((t, name))
                    count += 1
        for j, sp in splits.items():
            a, b, _ = edges[j]
            if b in self.adj.get(a, {}):
                self._split_edge(a, b, sp)
        return count

    def finish(self):
        """Edge lengths from final node positions: dist / min(1, drivability)."""
        for a, nb in self.adj.items():
            for b, e in nb.items():
                if a < b:
                    drv = min(1.0, max(1e-30, e["drv"]))
                    e["len"] = _d3(self.pos[a], self.pos[b]) / drv

    # --------------------------------------------------------------- search
    def path(self, start, goal, dir_mult=1.0, blocked=None):
        """Dijkstra like graphpath.getPath: cost = len * (dir_mult if against one-way)."""
        if start == goal:
            return [start], 0.0
        dist = {start: 0.0}
        prev = {}
        heap = [(0.0, start)]
        while heap:
            d, u = heapq.heappop(heap)
            if d > dist.get(u, 1e30):
                continue
            if u == goal:
                break
            for v, e in self.adj[u].items():
                if blocked and ((u, v) if u < v else (v, u)) in blocked:
                    continue
                c = e["len"]
                if e["oneway"] is not None and e["oneway"] != (u, v):
                    c *= dir_mult
                nd = d + c
                if nd < dist.get(v, 1e30):
                    dist[v] = nd
                    prev[v] = u
                    heapq.heappush(heap, (nd, v))
        if goal not in dist:
            return None, None
        out = [goal]
        while out[-1] != start:
            out.append(prev[out[-1]])
        return out[::-1], dist[goal]

    def closest_road(self, p, radius):
        """Nearest edge to p within radius: (node_a, node_b, distance) like map.findClosestRoad."""
        best = None
        cx, cy = int(p[0] // CELL), int(p[1] // CELL)
        span = int(radius // CELL) + 2
        seen = set()
        for ix in range(cx - span, cx + span + 1):
            for iy in range(cy - span, cy + span + 1):
                for k in self._ngrid.get((ix, iy), ()):
                    for m in self.adj[k]:
                        key = (k, m) if k < m else (m, k)
                        if key in seen:
                            continue
                        seen.add(key)
                        dist, t, _ = point_line_dist(p, self.pos[k], self.pos[m])
                        if best is None or dist < best[2]:
                            best = (k, m, dist, t)
        if best is None or best[2] > radius:
            return None
        k, m, dist, t = best
        return k, m, dist, t

    def index(self):
        self._ngrid = self._grid()


def build_graph(roads):
    g = Graph()
    for r in roads:
        g.add_road(r.get("id"), r["nodes"], r.get("drivability", 1.0),
                   r.get("lanes_left", 1), r.get("lanes_right", 1))
    stats = {"roads_nodes": len(g.pos)}
    stats["merge_end"] = g.merge_overlapping(end_only=True)
    stats["merge"] = g.merge_overlapping()
    stats["t_junctions"] = g.resolve_t_junctions()
    stats["x_junctions"] = g.resolve_x_junctions()
    stats["to_lines"] = g.merge_nodes_to_lines()
    stats["merge_final"] = g.merge_overlapping()
    g.finish()
    g.index()
    stats["nodes"] = len(g.pos)
    stats["edges"] = len(g._edges())
    return g, stats
