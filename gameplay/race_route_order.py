#!/usr/bin/env python3
"""
race_route_order.py - the driving order of every race that has corner markers (race_route_waypoints.tsv).

Carbon numbers the corner markers along the designed route of a race. The shortest road path between two
checkpoints is not always that route (it can cut through a barrier or take another road), so the corners are the
reference. This puts the checkpoints and the corners of a race into one order, each keeping its own order, so that
the route start -> ... -> finish over the exported roads is the shortest of all such orders. race_builder.py reads
the result and adds the corners as invisible route nodes between the checkpoints.

Usage:
    python gameplay/race_route_order.py --roads <roads> [--scan outputs/race_scan] [--out <file>]
    python gameplay/race_scan.py <vault folder> --roads <roads>        (scan and route order in one go)
<roads> is the road export: the items.level.json of the traffic node editor (one DecalRoad per line, the vertical offset
is taken off again), or a JSON list of road dicts {id, nodes [[x, y, z, width], ...], drivability, lanes_left, lanes_right}.
Default scan folder: outputs/race_scan/. Default output: <scan>/race_route_waypoints.tsv.

Output (race, seq, role, name, x, y, z): start, then the checkpoints and corners in driving order, then the finish.
Races without corners are not written (the builder keeps their checkpoint-to-checkpoint route).

The route over the roads is the BeamNG-like navgraph of region/beamng_graph.py (node merging, junctions, Dijkstra on
length), so the order follows what the game can drive on the roads as exported. A race whose points are off the roads or
cut off from each other is reported and written without an order.
"""
# stream bootstrap: make the shared library folders importable
import pathlib as _pl, sys as _sys
_sys.path[:0] = [str(_pl.Path(__file__).resolve().parents[1] / _d) for _d in ['common', 'region', 'scenery', 'solids_materials', 'gameplay', 'stream/modules/emitters', 'stream/modules/flares', 'stream/modules/lights', 'stream/modules/materials', 'stream/modules/probes', 'stream/modules/races', 'stream/modules/roads', 'stream/modules/sections', 'stream/modules/texture_anim', 'stream/modules/viewers', 'stream/modules/world_anim', 'stream/modules/zones']]

import argparse
import csv
import json
import math
import re

import beamng_graph as bg
from nfs_outputs import out_dir

# ---- settings -----------------------------------------------------------------------------------
ROUTE_FILE = "race_route_waypoints.tsv"
VERTICAL_OFFSET = 150.0        # taken off the heights of an items.level.json (the exporter adds it)
SNAP_RADIUS = 40.0             # a race point further than this from every road is off the roads
INF = float("inf")


def read_tsv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def load_roads(path, vertical_offset=VERTICAL_OFFSET):
    """The road export -> road dicts for the navgraph (BeamNG X/Y, NFS height without the vertical offset)."""
    text = _pl.Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, list):
        return data
    roads = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        if obj.get("class") != "DecalRoad":
            continue
        roads.append({"id": obj.get("name"), "drivability": obj.get("drivability", 1.0),
                      "lanes_left": obj.get("lanesLeft", 0), "lanes_right": obj.get("lanesRight", 1),
                      "nodes": [[n[0], n[1], n[2] - vertical_offset, n[3]] for n in obj["nodes"]]})
    return roads


def corner_number(row):
    return int(re.sub(r"\D", "", row["name"]) or 0)


def merged_order(objs, graph):
    """Order of one race: [(role, row)] start, checkpoints and corners interleaved, finish; (order, route length) or ([], INF)
    when a point is off the roads or the points are cut off from each other."""
    start = next(o for o in objs if o["role"] == "start")
    finish = next(o for o in objs if o["role"] == "finish")
    checkpoints = sorted((o for o in objs if o["role"] == "checkpoint"), key=lambda o: int(o["order"]))
    corners = sorted((o for o in objs if o["role"] == "corner"), key=corner_number)
    snapped = {}

    def snap(o):
        key = id(o)
        if key not in snapped:
            hit = graph.closest_road((float(o["x"]), float(o["y"]), float(o["z"])), SNAP_RADIUS)
            snapped[key] = None if not hit else (hit[0] if hit[3] < 0.5 else hit[1])
        return snapped[key]

    lengths = {}

    def length(a, b):
        key = (id(a), id(b))
        if key not in lengths:
            sa, sb = snap(a), snap(b)
            if sa is None or sb is None:
                value = INF
            elif sa == sb:
                value = 0.0
            else:
                path, _cost = graph.path(sa, sb, 1.0)
                value = sum(bg._d3(graph.pos[u], graph.pos[v]) for u, v in zip(path, path[1:])) if path else INF
            lengths[key] = lengths[(id(b), id(a))] = value
        return lengths[key]

    m, n = len(checkpoints), len(corners)

    def point(j, i, last):               # last = 0: the last point is checkpoint j (or the start), 1: it is corner i
        if j == 0 and i == 0:
            return start
        return checkpoints[j - 1] if last == 0 else corners[i - 1]

    # best[(j, i, last)] = (route length so far, previous state): j checkpoints and i corners used
    best = {(0, 0, 0): (0.0, None)}
    for j in range(m + 1):
        for i in range(n + 1):
            for last in (0, 1):
                state = (j, i, last)
                if state not in best:
                    continue
                cost, here = best[state][0], point(j, i, last)
                for nxt, target in (((j + 1, i, 0), checkpoints[j] if j < m else None), ((j, i + 1, 1), corners[i] if i < n else None)):
                    if target is None:
                        continue
                    total = cost + length(here, target)
                    if total < INF and total < best.get(nxt, (INF,))[0]:
                        best[nxt] = (total, state)
    ends = [(best[(m, n, last)][0] + length(point(m, n, last), finish), (m, n, last)) for last in (0, 1) if (m, n, last) in best]
    ends = [e for e in ends if e[0] < INF]
    if not ends:
        return [], INF
    total, state = min(ends)
    order = []
    while state is not None:
        j, i, last = state
        if not (j == 0 and i == 0):
            order.append(("checkpoint", checkpoints[j - 1]) if last == 0 else ("corner", corners[i - 1]))
        state = best[state][1]
    return [("start", start)] + order[::-1] + [("finish", finish)], total


def roads_from_corridors(corridors):
    """The road dicts of the traffic node editor (export_roads, height without the vertical offset) for the navgraph."""
    return [{"id": c.get("id"), "drivability": c.get("drivability", 1.0),
             "lanes_left": c.get("lanes_left", 0), "lanes_right": c.get("lanes_right", 1),
             "nodes": [list(n[:4]) for n in c["nodes"]]} for c in corridors]


def write_route_file(roads_path, scan, out_path, log=print):
    """Route order of every race with corners in <scan> over the road export -> out_path. Returns the number of races written."""
    return write_route_order(load_roads(roads_path), scan, out_path, log)


def write_route_order(roads, scan, out_path, log=print):
    """Same over road dicts already in memory (the editor passes its export roads). Returns the number of races written."""
    scan = _pl.Path(scan)
    races = {r["race"]: r for r in read_tsv(scan / "races.tsv")}
    by_race = {}
    for o in read_tsv(scan / "race_objects.tsv"):
        if o["x"]:
            by_race.setdefault(o["race"], []).append(o)
    graph, _stats = bg.build_graph(roads)
    lines = ["race\tseq\trole\tname\tx\ty\tz"]
    written = 0
    for race, objs in by_race.items():
        roles = {o["role"] for o in objs}
        if race not in races or "corner" not in roles or "start" not in roles or "finish" not in roles:
            continue
        order, total = merged_order(objs, graph)
        if total == INF:
            log("%s: a point is off the roads or cut off, no order written" % race)
            continue
        try:
            length = float(races[race]["race_length"])
            laps = max(int(races[race]["num_laps"] or 1), 1)
            log("%s: route %.2f of the vault length" % (race, total * laps / length))
        except (TypeError, ValueError, ZeroDivisionError):
            pass
        for seq, (role, o) in enumerate(order):
            lines.append("%s\t%d\t%s\t%s\t%s\t%s\t%s" % (race, seq, role, o["name"], o["x"], o["y"], o["z"]))
        written += 1
    _pl.Path(out_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return written


def main():
    ap = argparse.ArgumentParser(description="Driving order of the checkpoints and corners of every race with corners.")
    ap.add_argument("--roads", required=True, help="items.level.json of the traffic node editor, or a JSON list of road dicts")
    ap.add_argument("--scan", help="race_scan folder (default outputs/race_scan/)")
    ap.add_argument("--out", help="file to write (default <scan>/%s)" % ROUTE_FILE)
    args = ap.parse_args()
    scan = _pl.Path(args.scan) if args.scan else out_dir("race_scan")
    out = _pl.Path(args.out) if args.out else scan / ROUTE_FILE
    n = write_route_file(args.roads, scan, out)
    print("%d races written to %s" % (n, out))


if __name__ == "__main__":
    main()
