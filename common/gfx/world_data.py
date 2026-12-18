"""One section of a stream file decoded into the arrays the world renderer uploads. No GPU here: this runs in the loader thread.

A vertex is 52 bytes: position, normal (3 floats each), uv (2 floats), the baked colour as the game stores it (B, G, R, A), tangent
and its handedness (4 floats). A mesh part is (diffuse hash, first index, count, effect number, normal map hash). An instance is 12
floats, the three columns of (R, position), so that in the shader world = (dot(p, c0), dot(p, c1), dot(p, c2)) with p = (v, 1):
the same as v @ R + position."""
import struct

import numpy as np

from ..chunk.find import find_chunks
from ..mpk import solids as solids_reader
from ..pack import unpack as pk
from ..tpk import reader as tpk
from ..tracks import effects as effect_reader
from ..tracks import scenery as scenery_reader
from ..tracks import texture_anim, world_anim

VERTEX = np.dtype([('pos', '<f4', 3), ('normal', '<f4', 3), ('uv', '<f4', 2), ('color', '<u4'), ('tangent', '<f4', 4)])
BC_FORMATS = {34: (8, "bc1-rgba-unorm"), 36: (16, "bc2-rgba-unorm"), 38: (16, "bc3-rgba-unorm")}
# instances the game's main view does not draw: exclude_main_view, exclude_group_disable, low_platform_only. Not
# exclude_disable_rendering (bit 3) hides only what a scenery group gates (barriers): signs and other movers carry the bit too,
# are in no group and are drawn in the game.
HIDDEN_FLAGS = (1 << 1) | (1 << 4) | (1 << 18)
GATED_FLAG = 1 << 3


class Section(object):
    def __init__(self, number):
        self.number = number
        self.meshes = {}            # solid hash -> (vertices, indices, [(texture hash, first index, count)])
        self.solid_hashes = set()   # every solid the section holds, decoded here or already loaded
        self.textures = {}          # texture hash -> dict(format, w, h, levels=[(bytes, w, h)], usage)
        self.texture_hashes = set()
        self.info_keys = np.zeros((0, 4), np.uint32)
        self.info_index = np.zeros(0, np.int32)
        self.transforms = np.zeros((0, 12), np.float32)
        self.flags = np.zeros(0, np.uint32)
        self.guids = np.zeros(0, np.uint32)         # scenery guid of every instance: what the world_anim nodes are matched by
        self.ids = np.zeros((0, 2), np.int32)       # scenery section and instance number of every instance: what override groups name
        self.details = []           # per SceneryInfo (name, radius, hierarchy hash)
        self.gated = np.zeros(0, bool)              # per instance: named by a scenery group, set by gate()
        self.solid_names = {}       # solid hash -> name, of the solids decoded here
        self.tex_anims = []         # TextureAnimPacks (frame swap) this section holds
        self.anim_nodes = []        # world_anim rt_nodes this section holds (the library and the planes are in sections 2400 and 2600)
        self.lo = self.hi = None    # bounds of the instances
        self.notes = []
        self.markers = {}           # solid hash -> flare markers
        self.triggers = []          # emitter placements
        self.lights = []            # light-pack lights


def _mesh(solid):
    verts, offsets, total = [], [], 0
    for vs in solid.vertex_sets:
        v = np.zeros(len(vs), VERTEX)
        v['pos'] = vs.position
        if vs.texcoords is not None:
            v['uv'] = vs.texcoords
        v['normal'] = vs.normal if vs.normal is not None else (0.0, 0.0, 1.0)
        if vs.tangent is not None:
            v['tangent'][:, :3] = vs.tangent
        v['tangent'][:, 3] = vs.handedness if vs.handedness is not None else 1.0
        v['color'] = vs.color if vs.color is not None else 0xFF808080
        verts.append(v)
        offsets.append(total)
        total += len(v)
    indices, parts, first = [], [], 0
    for m in solid.materials:
        if m.vertex_set_index >= len(verts) or len(m.indices) < 3:
            continue
        idx = np.asarray(m.indices, np.uint32)
        idx = idx[:len(idx) // 3 * 3].reshape(-1, 3)
        idx = idx[(idx < len(verts[m.vertex_set_index])).all(axis=1)] + offsets[m.vertex_set_index]
        if not len(idx):
            continue
        indices.append(idx.reshape(-1))
        parts.append((getattr(m, 'diffuse_hash', None), first, idx.size, m.effect_id or 0, getattr(m, 'normal_hash', None)))
        first += idx.size
    solid.release()
    if not parts:
        return None
    return np.concatenate(verts), np.concatenate(indices).astype(np.uint32), parts


def _texture(t):
    if t.problem or t.data is None or not (0 < t.w <= 4096 and 0 < t.h <= 4096):
        return None
    if t.format in BC_FORMATS and t.w % 4 == 0 and t.h % 4 == 0:        # the GPU reads DXT as it is, mip maps included
        block, name = BC_FORMATS[t.format]
        levels, off, w, h = [], 0, t.w, t.h
        for _ in range(max(1, t.mips)):
            bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
            n = bw * bh * block
            if off + n > len(t.data):
                break
            levels.append((bytes(t.data[off:off + n]), w, h))
            off += n
            if w == 1 and h == 1:
                break
            w, h = max(1, w // 2), max(1, h // 2)
        return dict(format=name, block=block, w=t.w, h=t.h, levels=levels, usage=t.usage, blend=t.blend) if levels else None
    img = tpk.decode(t)
    if img is None:
        return None
    return dict(format="rgba8unorm", block=0, w=img[0], h=img[1], levels=[(bytes(img[2]), img[0], img[1])], usage=t.usage, blend=t.blend)


def decode(number, data, have_solids=(), have_textures=()):
    """Section `number` from its bytes. Solids and textures that are already loaded are named but not decoded again."""
    s = Section(number)
    if pk.packer(data[:24]):
        data = pk.unpack(data)
    for body, size in find_chunks(data, 0x80134000):
        try:
            solids = solids_reader.read_object_pack(data, body, size)
        except (ValueError, IndexError, struct.error) as exc:
            s.notes.append("solids: %s" % exc)
            continue
        for solid in solids:
            s.solid_hashes.add(solid.hash)
            if solid.hash in have_solids or solid.hash in s.meshes:
                continue
            try:
                m = _mesh(solid)
            except (ValueError, IndexError, struct.error) as exc:
                s.notes.append("%s: %s" % (solid.name, exc))
                continue
            if m is not None:
                s.meshes[solid.hash] = m
                s.solid_names[solid.hash] = solid.name
    for pack in tpk.find(data):
        for t in pack.textures():
            s.texture_hashes.add(t.key)
            if t.key in have_textures or t.key in s.textures:
                continue
            try:
                d = _texture(t)
            except (ValueError, IndexError, struct.error) as exc:
                s.notes.append("%s: %s" % (t.name, exc))
                continue
            if d is not None:
                d["scroll"] = texture_anim.scroll_of(t)      # None when it does not move
                d["name"] = t.name
                s.textures[t.key] = d
    try:
        s.markers = effect_reader.markers(data)
        s.triggers = effect_reader.triggers(data)
        s.lights = effect_reader.lights(data)
    except (ValueError, IndexError, struct.error) as exc:
        s.notes.append("effects: %s" % exc)
    scen = scenery_reader.parse_stream_scenery(data)
    try:
        s.tex_anims = texture_anim.read_packs(data)
        s.anim_nodes = world_anim.read_nodes(data)
    except (ValueError, IndexError, struct.error) as exc:
        s.notes.append("world_anim: %s" % exc)
    keys, index, trans, flags, guids, lo, hi, ids = [], [], [], [], [], [], [], []
    for sec in scen.sections.values():
        base = len(keys)
        keys += [list(i.solid_keys)[:4] for i in sec.infos]
        s.details += [(i.name, i.radius, i.hierarchy_hash) for i in sec.infos]
        for inst in sec.instances:
            if not 0 <= inst.info_index < len(sec.infos):
                continue
            (r0, r1, r2), p = inst.rotation, inst.position
            trans.append((r0[0], r1[0], r2[0], p[0], r0[1], r1[1], r2[1], p[1], r0[2], r1[2], r2[2], p[2]))
            index.append(base + inst.info_index)
            flags.append(inst.flags)
            guids.append(inst.scenery_guid)
            ids.append((sec.section_number, inst.instance_number))
            lo.append(inst.bbox_min)
            hi.append(inst.bbox_max)
    if trans:
        s.info_keys = np.array(keys, np.uint32).reshape(-1, 4)
        s.info_index = np.array(index, np.int32)
        s.transforms = np.array(trans, np.float32)
        s.flags = np.array(flags, np.uint32)
        s.guids = np.array(guids, np.uint32)
        s.ids = np.array(ids, np.int32)
        s.lo = np.min(np.array(lo, np.float32), axis=0)
        s.hi = np.max(np.array(hi, np.float32), axis=0)
    return s


def gate(section, group_names):
    """Mark the instances an override group of the region file names. group_names: {(scenery section, instance): [...]}."""
    if not group_names or not len(section.ids):
        section.gated = np.zeros(len(section.ids), bool)
        return
    named = np.fromiter(((a << 32) | b for a, b in group_names), np.int64, len(group_names))
    section.gated = np.isin((section.ids[:, 0].astype(np.int64) << 32) | section.ids[:, 1], named)


def hidden_bits(section):
    """Per instance, the flag bits that keep it out of the main view (0 = drawn)."""
    bits = section.flags & HIDDEN_FLAGS
    if len(section.gated) == len(bits):
        bits = bits | np.where(section.gated, section.flags & GATED_FLAG, 0).astype(bits.dtype)
    return bits


def batches(section, available, lod=0, show_hidden=False, with_source=False):
    """(transforms (n, 12) sorted by solid, [(solid hash, first instance, count)], missing solid hashes) of a section: every instance
    takes the solid of its object at this level of detail, else the nearest level that is loaded. with_source adds a fourth value:
    for every row of the transforms, the index of its instance in the section's arrays (to find the one a motion belongs to)."""
    order = sorted(range(4), key=lambda i: (abs(i - lod), i))
    per_info, missing = [], set()
    for keys in section.info_keys.tolist():
        wanted = keys[lod] or keys[0]
        pick = next((keys[i] for i in order if keys[i] and keys[i] in available), 0)
        if wanted and wanted not in available:
            missing.add(wanted)
        per_info.append(pick)
    if not len(section.info_index):
        return (np.zeros((0, 12), np.float32), [], missing) + ((np.zeros(0, np.int64),) if with_source else ())
    hashes = np.array(per_info, np.uint32)[section.info_index]
    keep = hashes != 0
    if not show_hidden:
        keep &= hidden_bits(section) == 0
    hashes, trans, source = hashes[keep], section.transforms[keep], np.flatnonzero(keep)
    order_ = np.argsort(hashes, kind="stable")
    hashes, trans, source = hashes[order_], trans[order_], source[order_]
    values, first, count = np.unique(hashes, return_index=True, return_counts=True)
    out = (trans, list(zip(values.tolist(), first.tolist(), count.tolist())), missing)
    return out + (source,) if with_source else out
