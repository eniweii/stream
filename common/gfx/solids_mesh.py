"""SolidObjects (common/mpk/solids) to a renderable Mesh, colours from the diffuse texture at each triangle's middle."""
import numpy as np

from ..tpk import reader as tpk
from .software import Mesh


class Sampler(object):
    """Diffuse colours by texture key from the texture packs of one or more files. Decoded textures are kept up to `budget` bytes
    (least recently used go first) and, with max_dim, shrunk so that no side is longer than that: a world has thousands."""
    def __init__(self, packs=(), budget=384 * 1024 * 1024, max_dim=None):
        from collections import OrderedDict
        self.textures = {}
        self.cache = OrderedDict()
        self.bytes = 0
        self.budget, self.max_dim = budget, max_dim
        for p in packs:
            for t in p.textures():
                self.textures.setdefault(t.key, t)

    def image(self, key):
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        t = self.textures.get(key)
        img = tpk.decode(t) if t is not None else None
        arr = None
        if img is not None:
            arr = np.frombuffer(img[2], np.uint8).reshape(img[1], img[0], 4)
            if self.max_dim and max(arr.shape[:2]) > self.max_dim:
                step = -(-max(arr.shape[:2]) // self.max_dim)
                arr = np.ascontiguousarray(arr[::step, ::step])
        self.cache[key] = arr
        if arr is not None:
            self.bytes += arr.nbytes
            while self.bytes > self.budget and len(self.cache) > 1:
                _k, old = self.cache.popitem(last=False)
                if old is not None:
                    self.bytes -= old.nbytes
        return arr


def prepare(solid):
    """[(positions (n,3), uv (n,2))] per vertex set of a solid, made once and kept on the solid."""
    prep = getattr(solid, "_prep", None)
    if prep is None:
        prep = []
        for vs in solid.vertex_sets:
            a = vs.position
            uv = vs.texcoords if vs.texcoords is not None else np.zeros((len(vs), 2), np.float32)
            nrm = vs.normal if vs.normal is not None else np.zeros((len(vs), 3), np.float32)
            prep.append((a, uv, nrm))
        solid._prep = prep
    return prep


def build(solids, sampler=None, hide=None):
    """Mesh of the given solids. hide(name) -> True leaves a solid out. Returns (Mesh, stats)."""
    pos, tris, cols, uvs, nrms, tmat = [], [], [], [], [], []
    textures, tex_index, tex_keys = [], {}, []
    ranges = {}             # (id(solid), vertex set) -> first vertex of it in the mesh: lets an animation move those vertices
    base = 0
    stats = dict(solids=0, triangles=0, textured=0, untextured=0, skinned=0)
    for s in solids:
        if hide is not None and hide(s.name):
            continue
        stats["solids"] += 1
        sets = prepare(s)
        stats["skinned"] += sum(1 for vs in s.vertex_sets if vs.blend_indices is not None)
        set_base = {}
        for si, (a, uv_, nr) in enumerate(sets):
            set_base[si] = base
            ranges[(id(s), si)] = base
            pos.append(a)
            uvs.append(uv_)
            nrms.append(nr)
            base += len(a)
        for m in s.materials:
            if len(m.indices) == 0 or m.vertex_set_index >= len(sets):
                continue
            idx = np.asarray(m.indices, np.int64).reshape(-1, 3)
            a, uv, _nr = sets[m.vertex_set_index]
            idx = idx[(idx < len(a)).all(axis=1)]
            img = sampler.image(m.diffuse_hash) if (sampler is not None and m.diffuse_hash) else None
            if img is not None:
                h, w = img.shape[:2]
                c = uv[idx].mean(axis=1)
                px = (np.floor(c[:, 0] * w).astype(np.int64)) % w
                py = (np.floor(c[:, 1] * h).astype(np.int64)) % h
                rgba = img[py, px]
                keep = rgba[:, 3] >= 100
                idx, colour = idx[keep], rgba[keep, :3]
                stats["textured"] += len(idx)
            else:
                colour = np.full((len(idx), 3), 160, np.uint8)
                stats["untextured"] += len(idx)
            tris.append(idx + set_base[m.vertex_set_index])
            cols.append(colour)
            if img is not None:
                key = m.diffuse_hash
                if key not in tex_index:
                    tex_index[key] = len(textures)
                    textures.append(img)
                    tex_keys.append(key)
                tmat.append(np.full(len(idx), tex_index[key], np.int64))
            else:
                tmat.append(np.full(len(idx), -1, np.int64))
            stats["triangles"] += len(idx)
    if not pos:
        empty = Mesh(np.zeros((0, 3)), np.zeros((0, 3), np.int64))
        empty.ranges = {}
        return empty, stats
    mesh = Mesh(np.concatenate(pos), np.concatenate(tris) if tris else np.zeros((0, 3), np.int64), np.concatenate(cols) if cols else None,
                normals=np.concatenate(nrms), uvs=np.concatenate(uvs), tri_mat=np.concatenate(tmat) if tmat else None, textures=textures, tex_keys=tex_keys)
    mesh.ranges = ranges
    return mesh, stats
