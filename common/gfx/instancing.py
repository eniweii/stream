"""Many placed copies of solids as one Mesh: a scenery section is a few thousand instances of a few hundred solids.

    placements = [(solid, R (3x3, rows), position (3)), ...]
    mesh, stats = build_instanced(placements, sampler, budget=200000)

A vertex lands at v * R + position (row vectors; Ternary world.js). The base mesh of every solid is made once and reused for all its
instances. When the placements would need more than `budget` triangles the rest are left out (stats['left_out']): the preview
never decimates a model into holes.
"""
import numpy as np

from . import solids_mesh
from .software import Mesh


def build_instanced(placements, sampler=None, budget=200000):
    base = {}
    pos, nrm, uvs, tris, cols, tmat, textures, tkeys = [], [], [], [], [], [], [], []
    tex_off, tex_index = {}, {}
    stats = dict(instances=0, left_out=0, triangles=0, solids=0, missing=0)
    vcount = 0
    for solid, R, p in placements:
        if solid is None:
            stats["missing"] += 1
            continue
        b = base.get(id(solid))
        if b is None:
            m, _st = solids_mesh.build([solid], sampler)
            solid.release()                       # the base mesh has what is needed; decode again if the solid is asked for later
            b = base[id(solid)] = m
            stats["solids"] += 1
            if len(m.textures):                  # textures shared by several solids are listed once (one draw call per texture)
                keys = m.tex_keys or [id(t) for t in m.textures]
                remap = np.zeros(len(m.textures), np.int64)
                for i, (k, t) in enumerate(zip(keys, m.textures)):
                    if k not in tex_index:
                        tex_index[k] = len(textures)
                        textures.append(t)
                        tkeys.append(k)
                    remap[i] = tex_index[k]
                tex_off[id(solid)] = remap
        if not len(b.triangles):
            continue
        if stats["triangles"] + len(b.triangles) > budget:
            stats["left_out"] += 1
            continue
        R = np.asarray(R, np.float32).reshape(3, 3)
        pos.append(b.positions @ R + np.asarray(p, np.float32))
        nrm.append((b.normals @ R) if b.normals is not None else np.zeros_like(b.positions))
        uvs.append(b.uvs if b.uvs is not None else np.zeros((len(b.positions), 2), np.float32))
        tris.append(b.triangles + vcount)
        cols.append(b.colors if b.colors is not None else np.full((len(b.triangles), 3), 160, np.uint8))
        tm = b.tri_mat.copy() if b.tri_mat is not None else np.full(len(b.triangles), -1, np.int64)
        if id(solid) in tex_off:
            tm[tm >= 0] = tex_off[id(solid)][tm[tm >= 0]]
        tmat.append(tm)
        vcount += len(b.positions)
        stats["instances"] += 1
        stats["triangles"] += len(b.triangles)
    if not pos:
        return Mesh(np.zeros((0, 3)), np.zeros((0, 3), np.int64)), stats
    return Mesh(np.concatenate(pos), np.concatenate(tris), np.concatenate(cols), np.concatenate(nrm), np.concatenate(uvs),
                np.concatenate(tmat), textures, tkeys), stats
