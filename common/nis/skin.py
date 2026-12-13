"""Skinning data of a person's solid: weights and skeleton bones per vertex, and a posed copy of its vertices.

A vertex of a person names up to three bones by number in its MATERIAL's palette (18 bytes of the material record); the palette
maps that number to a bone of the skeleton (Ternary geom.js: 'numbered in the material's palette'). Materials cover consecutive
runs of a vertex set, in order.
"""
import numpy as np

from . import anim


def skin_arrays(solid):
    """{vertex set index: (weights (n,3) float32, bones (n,3) int)} or {} when the solid has no skin data."""
    out, offs = {}, {}
    for si, vs in enumerate(solid.vertex_sets):
        if not len(vs) or vs.blend_weight is None or vs.blend_indices is None:
            continue
        out[si] = (np.asarray(vs.blend_weight, np.float32), np.zeros((len(vs), 3), np.int64))
    if not out:
        return out
    raw = {si: np.asarray(solid.vertex_sets[si].blend_indices, np.float64) for si in out}
    for m in solid.materials:
        si = m.vertex_set_index
        base = offs.get(si, 0)
        offs[si] = base + m.num_verts
        if si not in out:
            continue
        pal = np.array(getattr(m, "palette", ()) or (0,) * 18, np.int64)
        idx = np.clip(raw[si][base:base + m.num_verts].astype(np.int64), 0, len(pal) - 1)
        out[si][1][base:base + m.num_verts] = pal[idx]
    return out


def posed(solid, skin, arrays=None):
    """{vertex set index: (positions, normals)} of the solid in a pose: skin is skin_matrices(). arrays: skin_arrays(solid) if kept."""
    from ..gfx import solids_mesh
    arrays = arrays if arrays is not None else skin_arrays(solid)
    out = {}
    prep = solids_mesh.prepare(solid)
    for si, (w, b) in arrays.items():
        pos, _uv, nrm = prep[si]
        has_n = nrm is not None and len(nrm) and np.abs(nrm).sum() > 0
        out[si] = anim.skin_vertices(skin, pos, nrm if has_n else None, w, b)
    return out
