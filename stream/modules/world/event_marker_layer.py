"""Event markers in the World tab: the markers of stream/modules/races/event_markers.py (race engage triggers, car lot and safehouse gates)
as particle effects at their points, a ring at the trigger radius and, if asked, a ring model of GLOBAL/GLOBALB (FX_MARKER_RING_*).

The effects are sent to the render process as emitter placements (they are drawn by the same code as the scenery emitters); the circles and
the ring models go to the overlay layer "markers". Nothing here needs the GPU, so the functions are tested without it.
"""
import math
import os
import struct

import numpy as np

from common.chunk.find import find_chunks
from common.game.folder import GameFolder
from common.gfx import solids_mesh
from common.gfx.world_overlay import pack
from common.hash.hashing import vlt_hash
from common.mpk import solids as solids_reader
from common.pack import unpack as pk
from common.tpk import reader as tpk

FIELDS = ("kind", "name", "target", "template", "x", "y", "z", "radius", "effect", "free_roam", "note")
RING_PREFIX = "FX_MARKER_RING"
SOLID_LIST = 0x80134000
CIRCLE_SEGMENTS = 48
POLE = 8.0
KIND_COLOUR = {"engage": (0.25, 0.85, 1.0, 0.95), "carlot": (0.3, 1.0, 0.5, 0.95), "safehouse": (1.0, 0.8, 0.25, 0.95)}
NO_EFFECT = (0.6, 0.6, 0.6, 0.8)
IDENTITY = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def rows_as_dicts(rows):
    out = []
    for r in rows:
        d = dict(zip(FIELDS, r))
        for k in ("x", "y", "z", "radius"):
            d[k] = float(d[k]) if d[k] not in (None, "") else 0.0
        d["free_roam"] = int(d["free_roam"])
        out.append(d)
    return out


def placements(rows):
    """[(group hash, (x, y, z), rotation rows)] for the markers that have an effect in free roam (canyons have none)."""
    return [(vlt_hash(r["effect"]), (r["x"], r["y"], r["z"]), IDENTITY) for r in rows if r["effect"] and r["free_roam"]]


def _colour(r):
    return KIND_COLOUR.get(r["kind"], NO_EFFECT) if r["effect"] else NO_EFFECT


def _pairs(a, b):
    """Two (n, 3) arrays as vertices of n segments (or, with a third, of n triangles): a0 b0 a1 b1 ..."""
    return np.stack([a, b], axis=1).reshape(-1, 3)


def layer(rows, ring=None, fill=False, scale=1.0):
    """(lines, triangles) of the overlay layer: a circle at the radius and a pole at every free roam marker, the ring model (positions,
    triangles, colours of ring_models) standing at its point, and with fill a faint disc."""
    lp, lc, tp, tc = [], [], [], []
    angle = np.linspace(0.0, 2.0 * math.pi, CIRCLE_SEGMENTS + 1)
    for r in rows:
        if not r["free_roam"]:
            continue
        c = np.array(_colour(r), float)
        at = np.array((r["x"], r["y"], r["z"]), float)
        radius = r["radius"] or 5.0
        pts = at + np.stack([radius * np.cos(angle), radius * np.sin(angle), np.full(len(angle), 0.3)], axis=1)
        lp += [_pairs(pts[:-1], pts[1:]), _pairs(at[None, :], (at + (0, 0, POLE))[None, :])]
        lc += [np.tile(c, (CIRCLE_SEGMENTS * 2, 1)), np.tile(c, (2, 1))]
        if fill:
            centre = np.tile(at + (0, 0, 0.3), (CIRCLE_SEGMENTS, 1))
            tp.append(np.stack([centre, pts[:-1], pts[1:]], axis=1).reshape(-1, 3))
            tc.append(np.tile(c * (1, 1, 1, 0.15), (CIRCLE_SEGMENTS * 3, 1)))
        if ring is not None:
            pos, tris, cols = ring
            tp.append((pos * scale + at)[tris].reshape(-1, 3))
            rgb = np.repeat(np.asarray(cols, float) / 255.0, 3, axis=0)
            tc.append(np.concatenate([rgb, np.full((len(rgb), 1), 0.9)], axis=1))
    lines = pack(np.concatenate(lp), np.concatenate(lc)) if lp else None
    tris = pack(np.concatenate(tp), np.concatenate(tc)) if tp else None
    return lines, tris


NAME_COLOUR = {"YELLOW": (255, 214, 0), "LAVENDER": (184, 150, 255), "FUSHIA": (255, 0, 170), "GREEN": (0, 230, 60), "WHITE": (255, 255, 255),
               "ORANGE": (255, 128, 0), "TFK": (255, 255, 255)}


def _ring_mesh(solid):
    """(positions, triangles) of every material of a solid; the textures of these rings are alpha glows, so nothing is cut by alpha."""
    pos, tris, base = [], [], {}
    total = 0
    for si, (a, _uv, _nr) in enumerate(solids_mesh.prepare(solid)):
        base[si] = total
        pos.append(np.asarray(a, float))
        total += len(a)
    for m in solid.materials:
        if len(m.indices) == 0 or m.vertex_set_index not in base:
            continue
        idx = np.asarray(m.indices, np.int64).reshape(-1, 3)
        n = len(pos[m.vertex_set_index])
        tris.append(idx[(idx < n).all(axis=1)] + base[m.vertex_set_index])
    if not pos or not tris:
        return None
    return np.concatenate(pos), np.concatenate(tris)


def ring_models(game_root):
    """{solid name: (positions (n, 3), triangles (m, 3), colours (m, 3) uint8)} of the FX_MARKER_RING_* solids of GLOBAL/GLOBALB. The colour
    is the one in the name (YELLOW, GREEN, ...); a ring without a colour name takes the average of its texture."""
    folder = GameFolder(game_root, "CARBON")
    path = None
    for name in ("global/GLOBALB.LZC", "global/GLOBALB.BUN"):
        p = folder.path(name) if hasattr(folder, "path") else None
        if p and os.path.isfile(p):
            path = p
            break
    if path is None:
        return {}
    with open(path, "rb") as f:
        data = f.read()
    if pk.packer(data[:24]):
        data = pk.unpack(data)
    solids = []
    for body, size in find_chunks(data, SOLID_LIST):
        try:
            solids += solids_reader.read_object_pack(data, body, size)
        except (ValueError, IndexError, struct.error):
            continue
    sampler = solids_mesh.Sampler(tpk.find(data))
    out = {}
    for s in solids:
        name = str(s.name or "")
        if not name.upper().startswith(RING_PREFIX):
            continue
        got = _ring_mesh(s)
        if got is None:
            continue
        pos, tris = got
        colour = NAME_COLOUR.get(name.upper().rsplit("_", 1)[-1])
        if colour is None:
            colour = _average_colour(s, sampler)
        out[name] = (pos, tris, np.tile(np.array(colour, np.uint8), (len(tris), 1)))
    return out


def _average_colour(solid, sampler):
    for m in solid.materials:
        img = sampler.image(m.diffuse_hash) if m.diffuse_hash else None
        if img is not None:
            rgb = img[..., :3].reshape(-1, 3).astype(float)
            w = img[..., 3].reshape(-1).astype(float) + 1.0
            return tuple(int(v) for v in (rgb * w[:, None]).sum(axis=0) / w.sum())
    return (200, 200, 200)


def load(game_root):
    """What the World tab reads once: the marker rows and the ring models (a missing piece comes back as a note)."""
    import event_markers
    import race_scan
    notes = []
    rows = rows_as_dicts(event_markers.scan(race_scan.Vault.from_game_files(game_root), None, lambda *_: None))
    try:
        rings = ring_models(game_root)
        if not rings:
            notes.append("no FX_MARKER_RING models in GLOBAL/GLOBALB")
    except Exception as exc:
        rings = {}
        notes.append("ring models: %s: %s" % (type(exc).__name__, str(exc)[:80]))
    return dict(rows=rows, rings=rings, note="; ".join(notes))
