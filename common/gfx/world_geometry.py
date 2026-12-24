"""Emitted geometry: an emitter layer whose GeometryEmission names a solid (EmittedGeo_FX_MARKER_RING_YELLOW) spawns that solid, not a sprite.
The event marker groups use it for the rings that orbit the star and run along the ground. The solids are in GLOBAL/GLOBALB; a particle is
drawn as the solid scaled to the particle size, with its own material, shader and texture, modulated by the emitter colour."""
import os
import struct

import numpy as np

from ..chunk.find import find_chunks
from ..mpk import solids as solids_reader
from ..hash.hashing import bin_hash
from ..pack import unpack as pk
from . import solids_mesh, world_data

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


TURNS_PER_SECOND = 0.5  # how fast the ring texture runs round (an estimate, the game's rate is not known)
RING_SCALE = 0.5        # his comparison with the game
ORBIT_TURNS_PER_SECOND = 0.35  # how fast a tilted ring swings round the vertical (an estimate)
AZIMUTH_SPREAD = 11.3          # spreads the headings of the tilted rings, derived from the particle angle
ALPHA_GAIN = 3.0        # the emitter alpha is low (63/255): an estimate of what makes up for it
SHADED = ("FX_MARKER_RING", "DEBRIS_GEOMETRY")     # drawn with their own material, shader and texture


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
    packs = tpk.find(data)
    out = {}
    for body, size in find_chunks(data, SOLID_LIST):
        try:
            solids = solids_reader.read_object_pack(data, body, size)
        except (ValueError, IndexError, struct.error):
            continue
        for s in solids:
            name = str(s.name or "").upper()
            got = _mesh(s)
            if got is None:
                continue
            mesh = world_data._mesh(s) if name.startswith(SHADED) else None      # releases the solid: after _mesh
            out.setdefault(bin_hash(name), (got[0], got[1], name, mesh))
    wanted = set(h for t in out.values() if t[3] is not None for part in t[3][2] for h in (part[0], part[4]) if h)
    textures = {}
    for pack in packs:
        for t in pack.textures():
            if t.key in wanted and t.key not in textures:
                d = world_data._texture(t)
                if d is not None:
                    textures[t.key] = d
    return out, textures


class Solids(object):
    """The emitted solids of a game, read from GLOBALB on the first use."""

    def __init__(self, game_root):
        self.root, self.cache, self.error = game_root, None, ""
        self.textures = {}          # texture hash -> dict for WorldGpu._texture, of the shaded solids

    def get(self, key):
        """(unit positions, triangles, name, (vertices, indices, parts) or None) of the solid with this name hash, or None."""
        if self.cache is None:
            try:
                self.cache, self.textures = load(self.root) if self.root else ({}, {})
            except Exception as exc:
                self.cache, self.error = {}, "%s: %s" % (type(exc).__name__, str(exc)[:80])
        return self.cache.get(key)


def tint(name):
    return NAME_COLOUR.get(name.rsplit("_", 1)[-1], (1.0, 1.0, 1.0))


def _is_ring(template):
    return str(template[2]).startswith("FX_MARKER_RING")


def placed(points, ring, pos, size, angle, t=0.0, orbit=False):
    """Model points (k, 3) of the solid for every particle -> (particles, k, 3): at its own size times the particle size, lying as modelled
    (flat). The marker rings turn with time, so their texture runs round; other solids (the flare base ring) stay still.
    orbit (a layer with an InitialAngleRange): each marker ring is tilted by its particle angle and swings round the vertical, like a gyroscope."""
    points = np.asarray(points, float)
    turn = np.asarray(angle, float) + t * TURNS_PER_SECOND * 2.0 * np.pi if ring else np.zeros(len(pos))
    c, s = np.cos(turn)[:, None], np.sin(turn)[:, None]
    x = points[None, :, 0] * c - points[None, :, 1] * s
    y = points[None, :, 0] * s + points[None, :, 1] * c
    z = np.broadcast_to(points[None, :, 2], x.shape)
    if orbit and ring:
        tilt = np.asarray(angle, float)                             # random per particle within InitialAngleRange
        way = np.where(tilt < 0.0, -1.0, 1.0)                       # RandomRotationDirection
        head = tilt * AZIMUTH_SPREAD + way * t * ORBIT_TURNS_PER_SECOND * 2.0 * np.pi
        ct, st = np.cos(tilt)[:, None], np.sin(tilt)[:, None]
        y, z = y * ct - z * st, y * st + z * ct                     # tilt about the X axis
        ch, sh = np.cos(head)[:, None], np.sin(head)[:, None]
        x, y = x * ch - y * sh, x * sh + y * ch                     # then turn to the heading
    local = np.stack([x, y, z], axis=-1)
    return local * (np.asarray(size, float) * (RING_SCALE if ring else 1.0))[:, None, None] + np.asarray(pos, float)[:, None, :]


def shaded(template, pos, size, colour, angle, t=0.0, orbit=False):
    """(vertices, indices, parts) of the particles in the world's vertex format, to be drawn with the solid's own materials.
    The particle colour and alpha multiply the vertex colour (stored B, G, R, A)."""
    verts, indices, parts = template[3]
    n, k, ring = len(pos), len(verts), _is_ring(template)
    out = np.tile(verts, n)
    out["pos"] = placed(verts["pos"], ring, pos, size, angle, t, orbit).reshape(-1, 3)
    for field, axes in (("normal", slice(None)), ("tangent", slice(0, 3))):
        turned = placed(verts[field][:, axes], ring, np.zeros((n, 3)), np.ones(n) / (RING_SCALE if ring else 1.0), angle, t, orbit)
        out[field][:, axes] = turned.reshape(-1, 3)
    bgra = verts["color"].copy().view(np.uint8).reshape(k, 4).astype(float)
    gain = np.asarray(colour, float)[:, [2, 1, 0, 3]] * (1.0, 1.0, 1.0, ALPHA_GAIN)
    out["color"] = np.clip(bgra[None] * gain[:, None, :], 0, 255).astype(np.uint8).reshape(-1, 4).copy().view("<u4").reshape(-1)
    idx = (np.asarray(indices, np.int64)[None, :] + np.arange(n)[:, None] * k)          # (particles, indices)
    all_indices, all_parts, first = [], [], 0
    for diffuse, i0, ni, effect, normal in parts:                   # one draw per material, whatever the number of particles
        chunk = idx[:, i0:i0 + ni].reshape(-1)
        all_indices.append(chunk)
        all_parts.append((diffuse, first, len(chunk), effect, normal))
        first += len(chunk)
    return out, np.concatenate(all_indices).astype(np.uint32), all_parts


def instances(template, pos, size, colour, angle, t=0.0, orbit=False):
    """(vertices (k, 3), colours (k, 4)) as flat coloured triangles, for the solids that are not drawn with their materials."""
    tpos, tris = template[0], template[1]
    out = placed(np.asarray(tpos, float)[tris].reshape(-1, 3), _is_ring(template), pos, size, angle, t, orbit)
    colour = np.asarray(colour, float)
    col = np.concatenate([colour[:, :3] * np.array(tint(template[2])), np.clip(colour[:, 3:4], 0.0, 1.0)], axis=1)
    return out.reshape(-1, 3), np.repeat(col, len(tris) * 3, axis=0)


def ribbons(pos, half, colour, age, placements, eye):
    """(vertices, indices) of a RenderLinked layer in the world's vertex format: per placement the particles in order of age, joined by a
    strip as wide as the particle, turned to the camera. The particle texture runs once across and once along the strip. pos / half / colour /
    age are flat, placement after placement, the same number in each."""
    empty = (np.zeros(0, world_data.VERTEX), np.zeros(0, np.uint32))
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
    out = np.zeros((placements, m, 2), world_data.VERTEX)
    out["pos"] = p[:, :, None, :] + side[:, :, None, :] * (h[:, :, None, :] * np.array((-1.0, 1.0))[None, None, :, None])
    out["normal"] = (0.0, 0.0, 1.0)
    out["tangent"] = (1.0, 0.0, 0.0, 1.0)
    out["uv"][..., 0] = (0.0, 1.0)
    out["uv"][..., 1] = np.linspace(0.0, 1.0, m)[None, :, None]
    bgra = np.clip(c[..., [2, 1, 0, 3]] * (128.0, 128.0, 128.0, 255.0), 0, 255).astype(np.uint8)        # 128 = the neutral vertex colour
    out["color"] = np.repeat(bgra[:, :, None, :], 2, axis=2).copy().view("<u4")[..., 0]
    base = np.arange(placements * m * 2).reshape(placements, m, 2)
    q = (base[:, :-1, 0], base[:, 1:, 0], base[:, :-1, 1], base[:, :-1, 1], base[:, 1:, 0], base[:, 1:, 1])
    return out.reshape(-1), np.stack(q, axis=-1).reshape(-1).astype(np.uint32)
