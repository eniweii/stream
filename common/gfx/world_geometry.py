"""Emitted geometry: an emitter layer whose GeometryEmission names a solid (EmittedGeo_FX_MARKER_RING_YELLOW) spawns that solid, not a sprite.
The event marker groups use it for the rings that orbit the star and run along the ground. The solids are in GLOBAL/GLOBALB; a particle is
drawn as the solid scaled to the particle size, flat in the XY plane (the layers' axis constraint), tinted by the emitter colour."""
import os
import struct

import numpy as np

from ..chunk.find import find_chunks
from ..mpk import solids as solids_reader
from ..hash.hashing import bin_hash
from ..pack import unpack as pk
from . import solids_mesh

PREFIX = "EmittedGeo_"
SOLID_LIST = 0x80134000
NAME_COLOUR = {"YELLOW": (1.0, 0.84, 0.0), "LAVENDER": (0.72, 0.59, 1.0), "FUSHIA": (1.0, 0.0, 0.67), "GREEN": (0.0, 0.9, 0.24),
               "WHITE": (1.0, 1.0, 1.0), "ORANGE": (1.0, 0.5, 0.0), "TFK": (0.3, 0.55, 1.0)}


def geometry_key(f):
    """Bin hash of the solid an emitter layer emits (GeometryEmission mEnum is the hash of the solid name, e.g. of FX_MARKER_RING_TFK), or None
    when the layer emits sprites. A name (EmittedGeo_<solid>) is accepted too."""
    g = f.get("geometryemission")
    name = g.get("mEnum") if isinstance(g, dict) else g
    if isinstance(name, int) and not isinstance(name, bool) and name > 0:
        return name
    if isinstance(name, str) and name.startswith(PREFIX) and not name.upper().endswith("NONE"):
        return bin_hash(name[len(PREFIX):].upper())
    return None


def odd_value(f):
    """The GeometryEmission value of a layer when it names something but geometry_name could not read it (for the status note), else None."""
    g = f.get("geometryemission")
    if not g or geometry_key(f) is not None:
        return None
    name = g.get("mEnum") if isinstance(g, dict) else g
    if isinstance(name, str) and name.upper().endswith("NONE"):
        return None
    if name in (0, None, ""):
        return None
    return repr(g)[:100]


def _mesh(solid):
    pos, tris, base, total = [], [], {}, 0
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


SUBDIVIDE = 4           # each ring triangle is cut into SUBDIVIDE^2, so the texture can be sampled finely enough at the corners
TURNS_PER_SECOND = 0.5  # how fast the ring texture runs round (an estimate, the game's rate is not known)
RING_SCALE = 0.8        # marker rings looked a little large beside the game
ALPHA_GAIN = 3.0        # the emitter alpha is low (63/255) and the game adds light; the overlay only blends


def _textured(solid, sampler):
    """(positions, triangles, rgba per vertex) of a solid subdivided and coloured from its textures, or None without a texture."""
    pos, col = [], []
    sets = solids_mesh.prepare(solid)
    k = SUBDIVIDE
    bary = []
    for i in range(k):
        for j in range(k - i):
            bary.append(((i, j), (i + 1, j), (i, j + 1)))
            if i + j < k - 1:
                bary.append(((i + 1, j), (i + 1, j + 1), (i, j + 1)))
    w = np.array([[((k - i - j) / k, i / k, j / k) for i, j in t] for t in bary])          # (S, 3 corners, 3 weights)
    for m in solid.materials:
        img = sampler.image(m.diffuse_hash) if m.diffuse_hash else None
        if img is None or len(m.indices) == 0 or m.vertex_set_index >= len(sets):
            continue
        a, uv, _nr = sets[m.vertex_set_index]
        idx = np.asarray(m.indices, np.int64).reshape(-1, 3)
        idx = idx[(idx < len(a)).all(axis=1)]
        p = np.einsum("scw,twd->tscd", w, np.asarray(a, float)[idx]).reshape(-1, 3)
        t = np.einsum("scw,twd->tscd", w, np.asarray(uv, float)[idx]).reshape(-1, 2)
        t = t - np.floor(t)
        h, wd = img.shape[0], img.shape[1]
        texel = img[np.minimum((t[:, 1] * h).astype(int), h - 1), np.minimum((t[:, 0] * wd).astype(int), wd - 1)]
        pos.append(p)
        col.append(texel.astype(float) / 255.0)
    if not pos:
        return None
    pos, col = np.concatenate(pos), np.concatenate(col)
    return pos, np.arange(len(pos)).reshape(-1, 3), col


def load(game_root):
    """{bin hash of the solid name: (unit positions (n, 3), triangles (m, 3), UPPER NAME)} of the solids of GLOBAL/GLOBALB."""
    from ..game.folder import GameFolder
    folder = GameFolder(game_root, "CARBON")
    path = None
    for name in ("global/GLOBALB.LZC", "global/GLOBALB.BUN"):
        p = folder.path(name) if hasattr(folder, "path") else None
        if p and os.path.isfile(p):
            path = p
            break
    if path is None:
        return {}
    with open(path, "rb") as fh:
        data = fh.read()
    if pk.packer(data[:24]):
        data = pk.unpack(data)
    from ..tpk import reader as tpk
    sampler = solids_mesh.Sampler(tpk.find(data))
    out = {}
    for body, size in find_chunks(data, SOLID_LIST):
        try:
            solids = solids_reader.read_object_pack(data, body, size)
        except (ValueError, IndexError, struct.error):
            continue
        for s in solids:
            name = str(s.name or "").upper()
            got = _textured(s, sampler) if name.startswith(("FX_MARKER_RING", "DEBRIS_GEOMETRY")) else None
            if got is not None:
                out.setdefault(bin_hash(name), (got[0], got[1], name, got[2]))
                continue
            got = _mesh(s)
            if got is not None:
                out.setdefault(bin_hash(name), (got[0], got[1], name, None))
    return out


class Solids(object):
    """The emitted solids of a game, read from GLOBALB on the first use."""

    def __init__(self, game_root):
        self.root, self.cache, self.error = game_root, None, ""

    def get(self, key):
        """(unit positions, triangles, name) of the solid with this name hash, or None."""
        if self.cache is None:
            try:
                self.cache = load(self.root) if self.root else {}
            except Exception as exc:
                self.cache, self.error = {}, "%s: %s" % (type(exc).__name__, str(exc)[:80])
        return self.cache.get(key)


def tint(name):
    return NAME_COLOUR.get(name.rsplit("_", 1)[-1], (1.0, 1.0, 1.0))


def instances(template, pos, size, colour, angle, name=None, t=0.0):
    """(vertices (k, 3), colours (k, 4)) of the particles as triangles: the solid at its own size times the particle size at every position,
    lying as modelled (flat). The marker rings turn with time, so their texture runs round; other solids (the flare base ring) stay still."""
    tpos, tris = template[0], template[1]
    name = name or (template[2] if len(template) > 2 else "")
    texel = template[3] if len(template) > 3 else None
    verts = tpos[tris]                                              # (T, 3, 3)
    ring = str(name).startswith("FX_MARKER_RING")
    turn = np.asarray(angle, float) + t * TURNS_PER_SECOND * 2.0 * np.pi if ring else np.zeros(len(pos))
    c, s = np.cos(turn)[:, None, None], np.sin(turn)[:, None, None]
    x = verts[None, ..., 0] * c - verts[None, ..., 1] * s
    y = verts[None, ..., 0] * s + verts[None, ..., 1] * c
    z = np.broadcast_to(verts[None, ..., 2], x.shape)
    local = np.stack([x, y, z], axis=-1)
    out = local * (np.asarray(size, float) * (RING_SCALE if ring else 1.0))[:, None, None, None] + np.asarray(pos, float)[:, None, None, :]
    colour = np.asarray(colour, float)
    base = colour[:, :3] * np.array(tint(name))
    if texel is None:
        col = np.concatenate([base, np.clip(colour[:, 3:4], 0.0, 1.0)], axis=1)
        return out.reshape(-1, 3), np.repeat(col, len(tris) * 3, axis=0)
    tc = texel[tris].reshape(-1, 4)                                  # (T * 3, 4): light and alpha of the texture at each corner
    rgb = base[:, None, :] * tc[None, :, :3].max(axis=2, keepdims=True)
    alpha = np.clip(colour[:, None, 3:4] * tc[None, :, 3:4] * ALPHA_GAIN, 0.0, 1.0)
    return out.reshape(-1, 3), np.concatenate([rgb, alpha], axis=2).reshape(-1, 4)


ACROSS = np.array([-1.0, -0.5, 0.0, 0.5, 1.0])      # the strip's columns, side to side
SOFT = np.array([0.0, 0.6, 1.0, 0.6, 0.0])          # their share of the particle's alpha (soft edges)


def ribbons(pos, half, colour, age, placements, eye):
    """(vertices (k, 3), colours (k, 4)) of a RenderLinked layer: per placement the particles in order of age, joined by a strip as wide as the
    particle, turned to the camera. pos / half / colour / age are flat, placement after placement, the same number in each."""
    empty = (np.zeros((0, 3)), np.zeros((0, 4)))
    m = len(pos) // max(placements, 1)
    if m < 2 or len(pos) != m * placements:          # nothing to join, or cut by the sprite budget
        return empty
    p = np.asarray(pos, float).reshape(placements, m, 3)
    order = np.argsort(np.asarray(age, float).reshape(placements, m), axis=1)[..., None]
    p = np.take_along_axis(p, order, axis=1)
    h = np.take_along_axis(np.asarray(half, float).reshape(placements, m, 1), order, axis=1)
    c = np.take_along_axis(np.asarray(colour, float).reshape(placements, m, 4), order, axis=1)
    along = np.gradient(p, axis=1)
    side = np.cross(along, np.asarray(eye, float) - p)
    length = np.linalg.norm(side, axis=-1, keepdims=True)
    side = np.where(length > 1e-9, side / np.maximum(length, 1e-9), 0.0)
    points = p[:, :, None, :] + side[:, :, None, :] * (h[:, :, None, :] * ACROSS[None, None, :, None])      # (e, m, 5, 3)
    cols = np.repeat(c[:, :, None, :], len(ACROSS), axis=2)
    cols[..., 3] *= SOFT[None, None, :]

    def triangles(a):
        q00, q01, q10, q11 = a[:, :-1, :-1], a[:, :-1, 1:], a[:, 1:, :-1], a[:, 1:, 1:]
        return np.stack([q00, q10, q01, q01, q10, q11], axis=3).reshape(-1, a.shape[-1])
    return triangles(points), triangles(cols)

