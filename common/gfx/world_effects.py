"""Flares, particle emitters and light-pack lights of the streamed world, drawn as camera-facing sprites.

Definitions come from the game: the attribute bins (classes emittergroup, emitterdata, light_flares_cg) and the textures of
GLOBAL/GLOBALB plus the loaded sections. Flare size and fading follow the game's flare renderer (as in Hyperlinked); particle
motion follows the rules used for the BeamNG emitter port (beamng/particles): see simulate().

Not reproduced: the game's hermite curves (linear here), AxisConstraint and RenderLinked (every particle faces the camera),
on/off cycles, flare reflections."""
import math
import os

import numpy as np

from ..pack import unpack as pk
from ..tpk import reader as tpk
from ..tracks import effects as tracks

SPRITE = np.dtype([('pos', '<f4', 3), ('half', '<f4'), ('colour', '<f4', 4), ('uv', '<f4', 4), ('angle', '<f4'), ('pad', '<f4', 3)])
MAX_SPRITES = 40000
MAX_PER_LAYER = 160
# flare type -> vault collection per layer: the order NFSC.exe stores them in (stream/modules/flares/flare_report.py)
FLARE_KEYS = [0x356F692A, 0xA95AB5AD, 0xB60DAC69, 0xD364E8AC, 0x30EA58B4, 0x35CE359C, 0xF51BF17F, 0xDDE4B816, 0x44C51B58, 0x93007A08,
              0x0299E454, 0x47CB2AD7, 0xB740451C, 0x4FF2B81C, 0x85D7B2BA, 0x1A58D63A, 0x91E89CE5, 0x950BBF97, 0xE61B9443, 0x98E7607C,
              0xBF79F943, 0x55EAA808, 0x8D397462, 0x21B44AAE, 0x0215CA40, 0x2A9BE304, 0x4B810536, 0x4118B9E2, 0x238FB6BF, 0x550B245A,
              0x1F6E6550, 0x908A4AD4]
FLARE_LAYERS = {0: (0, 1), 1: (2,), 2: (3,), 3: (4,), 4: (5,), 5: (6,), 6: (7,), 7: (8,), 8: (0, 1), 9: (0, 1), 10: (9,), 11: (10,),
                12: (11,), 13: (12,)}
FLARE_TEXTURES = ["HEADLIGHTFLAREINNER", "HEADLIGHTFLAREOUTER", "HEADLIGHTGLOW", "HEADLIGHTCATSEYE", "LAMPPOSTFLARE"]
BLINK = {17: 0.4, 18: 0.5, 19: 0.45, 29: 0.45}          # half periods, seconds
RACE_ONLY = (15,)                                       # red catseyes: only while racing
FLARE_NEAR, FLARE_FAR = math.sqrt(30000.0), math.sqrt(40000.0)


def bin_hash(text):
    h = 0xFFFFFFFF
    for c in text.encode('latin-1'):
        h = (h * 33 + c) & 0xFFFFFFFF
    return h


def _num(f, key, default=0.0):
    v = f.get(key.lower(), default)
    return float(v) if isinstance(v, (int, float)) else default


def _vec(f, key, default=0.0):
    v = f.get(key.lower())
    if isinstance(v, dict):
        v = [v.get(a, default) for a in "XYZW" if a in v]
    v = list(v) if isinstance(v, (list, tuple)) else []
    return np.array((v + [default] * 4)[:4], float)


def _fields(collection):
    """{lower-case field name: plain value} of a vault row, parents included."""
    from ..vlt.reader import _plain
    return dict((str(k).lower(), _plain(v)) for k, v in collection.items())


class Definitions(object):
    """Looks flare and emitter rows up in the attribute database (None: nothing is found)."""

    def __init__(self, db):
        self.db = db
        self._flares, self._groups = {}, {}
        self.missing = set()

    def flare(self, type_):
        """[layer dicts] of a flare type."""
        if type_ not in self._flares:
            out = []
            for index in FLARE_LAYERS.get(type_, (type_,)):
                row = self.db.find("light_flares_cg", FLARE_KEYS[index]) if self.db is not None and 0 <= index < 32 else None
                if row is None:
                    continue
                f = _fields(row)
                colour = _vec(f, "colour")
                if colour[:3].max(initial=0.0) > 1.5:
                    colour = colour / 255.0
                tex = int(_num(f, "flare_texture"))
                out.append(dict(colour=colour, min_size=_num(f, "MinSize"), max_size=_num(f, "MaxSize"), min_scale=_num(f, "MinScale", 1.0),
                                max_scale=_num(f, "Maxscale", 1.0), power=_num(f, "Power", 1.0), zbias=_num(f, "ZBias"),
                                texture=bin_hash(FLARE_TEXTURES[tex] if 0 <= tex < len(FLARE_TEXTURES) else FLARE_TEXTURES[2])))
            self._flares[type_] = out
        return self._flares[type_]

    def layers(self, group_hash):
        """[field dicts of emitterdata] of an emitter group."""
        if group_hash not in self._groups:
            out = []
            row = self.db.find("emittergroup", group_hash) if self.db is not None else None
            if row is None:
                data = self.db.find("emitterdata", group_hash) if self.db is not None else None
                if data is None:
                    self.missing.add(group_hash)
                else:
                    out.append(_fields(data))               # a single emitter used by its own name (the event marker effects)
            else:
                emitters = _fields(row).get("emitters") or {}
                for e in (emitters.get("Data", []) if isinstance(emitters, dict) else emitters):
                    key = e.get("CollectionKey") if isinstance(e, dict) else None
                    if isinstance(key, str) and key.lower().startswith("0x"):
                        key = int(key, 16)
                    data = self.db.find("emitterdata", key) if key else None
                    if data is not None:
                        out.append(_fields(data))
            self._groups[group_hash] = out
        return self._groups[group_hash]


def _random(i, cycle, seed, k):
    """A repeatable number in [0, 1) per particle, birth and purpose."""
    x = np.sin(i * 12.9898 + cycle * 78.233 + seed * 37.719 + k * 4.581) * 43758.5453
    return x - np.floor(x)


def simulate(f, origins, rotations, t):
    """Particles of one emitter layer at time t for every placement at once.
    f: emitterdata fields; origins (n, 3); rotations (n, 3, 3), rows = local axes in world space.
    -> (positions (m, 3), half sizes (m,), colours (m, 4), angles (m,), age in seconds (m,))"""
    empty = (np.zeros((0, 3)), np.zeros(0), np.zeros((0, 4)), np.zeros(0), np.zeros(0))
    rate = _num(f, "NumParticles") * (1.0 - min(max(_num(f, "NumParticlesVariance"), 0.0), 1.0))
    life = min(_num(f, "Life", 1.0), 60.0) * (1.0 - min(max(_num(f, "LifeVariance"), 0.0), 1.0) / 2.0)
    if rate <= 0 or life <= 0 or not len(origins):
        return empty
    n = int(min(max(math.ceil(rate * life), 1), MAX_PER_LAYER))
    rate = min(rate, n / life)                          # capped: fewer particles, same life
    period = n / rate
    idx = np.arange(n, dtype=float)
    shifted = t - (idx + 0.5) / rate
    age, cycle = np.mod(shifted, period), np.floor(shifted / period)
    alive = age < life
    idx, age, cycle = idx[alive], age[alive], cycle[alive]
    m, e = len(idx), len(origins)
    if not m:
        return empty
    seed = np.arange(e, dtype=float)[:, None] * 17.0
    rnd = lambda k: _random(idx[None, :], cycle[None, :], seed, k)                     # (e, m)
    exact = bool(f.get("eliminateunnecessaryrandomness"))
    spread_of = (lambda k: rnd(k)) if exact else (lambda k: rnd(k) * 2.0 - 1.0)
    speed = _num(f, "Speed")
    if speed != 0:                                                                    # cone or disc around the local Z axis
        v = abs(speed) * (1.0 - min(max(_num(f, "SpeedVariance"), 0.0), 1.0) * rnd(1))
        spread = math.radians(_num(f, "SpreadAngle"))
        theta = (math.pi / 2 + (rnd(2) - 0.5) * spread) if f.get("spreadasdisc") else rnd(2) * spread / 2.0
        phi = rnd(3) * 2.0 * math.pi
        vel = np.stack([np.sin(theta) * np.cos(phi) * v, np.sin(theta) * np.sin(phi) * v, np.cos(theta) * v], axis=-1)
    else:                                                                             # a box of velocities
        vs, vd = _vec(f, "VelocityStart")[:3], _vec(f, "VelocityDelta")[:3]
        vel = np.stack([vs[a] + vd[a] * spread_of(4 + a) for a in range(3)], axis=-1)
    centre, extent = _vec(f, "VolumeCenter")[:3], _vec(f, "VolumeExtent")[:3]
    start = np.stack([centre[a] + extent[a] * (rnd(7 + a) - 0.5) for a in range(3)], axis=-1)
    vel = np.einsum('emk,ekj->emj', vel, rotations)                                   # to world space: v @ rows
    start = np.einsum('emk,ekj->emj', start, rotations) + origins[:, None, :]
    gravity = _num(f, "Gravity")
    if gravity != 0:                                                                  # replaces the acceleration
        accel = np.zeros((e, m, 3))
        accel[..., 2] = -gravity
    else:
        a0, ad = _vec(f, "AccelStart")[:3], _vec(f, "AccelDelta")[:3]
        accel = np.stack([a0[a] + ad[a] * spread_of(10 + a) for a in range(3)], axis=-1)
    drag = _num(f, "Drag")
    travel = np.broadcast_to(age, (e, m))
    if drag > 0:                                                                      # the game's drag grows with speed
        speed_now = np.linalg.norm(vel, axis=-1)
        k = drag * np.maximum(speed_now, 1e-6)
        travel = np.where(speed_now > 1e-6, np.log1p(k * age) / k, travel)
    pos = start + vel * travel[..., None] + 0.5 * accel * (age[None, :, None] ** 2)
    u = age / life
    keys = _vec(f, "KeyPositions")
    keys = np.maximum.accumulate(keys / 3.0) if keys.any() else np.array([0.0, 1 / 3, 2 / 3, 1.0])
    sizes = _vec(f, "Size", 1.0)
    half = np.interp(u, keys, sizes) / 2.0
    rgba = np.array([[(int(_num(f, "Color%d" % (c + 1), 0xFFFFFFFF)) >> s) & 255 for s in (24, 16, 8, 0)] for c in range(4)]) / 255.0
    colour = np.stack([np.interp(u, keys, rgba[:, c]) for c in range(4)], axis=-1)
    angle = np.radians(abs(_num(f, "InitialAngleRange")) * (rnd(13) - 0.5) + _num(f, "RotationalVelocity") * age[None, :])
    return (pos.reshape(-1, 3), np.tile(half, e), np.tile(colour, (e, 1)), angle.reshape(-1), np.tile(age, e))


def global_textures(game_root):
    """{hash: Texture} of GLOBAL/GLOBALB (flares and most particle sprites)."""
    from ..game.folder import GameFolder
    folder = GameFolder(game_root, "CARBON")
    out = {}
    for name in ("global/GLOBALB.LZC", "global/GLOBALB.BUN"):
        path = folder.path(name) if hasattr(folder, "path") else None
        if path and os.path.isfile(path):
            with open(path, "rb") as f:
                data = f.read()
            if pk.packer(data[:24]):
                data = pk.unpack(data)
            for pack in tpk.find(data):
                for t in pack.textures():
                    out.setdefault(t.key, t)
    return out


_INDEX = {}         # game root -> {texture hash: path} of the BUN / LZC files of GLOBAL and FRONTEND, made on the first hash GLOBALB lacks
INDEX_DIRS = ("global", "frontend")


def _texture_files(game_root):
    from ..game.folder import GameFolder
    folder = GameFolder(game_root, "CARBON")
    for d in INDEX_DIRS:
        base = folder.path(d)
        if base and os.path.isdir(base):
            for name in sorted(os.listdir(base)):
                if name.lower().endswith((".bun", ".lzc")):
                    yield os.path.join(base, name)


def _read_packs(path):
    with open(path, "rb") as f:
        data = f.read()
    if pk.packer(data[:24]):
        data = pk.unpack(data)
    return tpk.find(data)


def find_texture(game_root, key):
    """The tpk Texture of a hash that GLOBALB does not hold, from the other BUN / LZC files of GLOBAL and FRONTEND (None when no file has it)."""
    index = _INDEX.get(game_root)
    if index is None:
        index = _INDEX[game_root] = {}
        for path in _texture_files(game_root):
            try:
                for pack in _read_packs(path):
                    for t in pack.textures():
                        index.setdefault(t.key, path)
            except Exception:
                continue
    path = index.get(key)
    if path is None:
        return None
    for pack in _read_packs(path):
        for t in pack.textures():
            if t.key == key:
                return t
    return None


class LazyTextures(dict):
    """GLOBALB's textures; a hash it does not hold is looked up once in the other files (the icons of the event markers live elsewhere)."""

    def __init__(self, base, game_root):
        dict.__init__(self, base)
        self.root = game_root
        self.tried = set()

    def __contains__(self, key):
        if dict.__contains__(self, key):
            return True
        if key in self.tried or not isinstance(key, int) or key <= 0:
            return False
        self.tried.add(key)
        t = find_texture(self.root, key)
        if t is not None:
            self[key] = t
        return t is not None

