"""The road reflection: the scene mirrored in the plane of the road under the camera. Only the geometry of it lives here; the draw
is WorldGpu._mirror_pass and the shader that reads it is the game's own (IDI_WORLDREFLECT_FX, MISCMAP1 by screen position)."""
import numpy as np

from . import world_pick
from ..shaders.build import ROAD_EFFECT

CLIP_SCALE = 0.5            # depth of the oblique clip plane: a point of height z above the road gets 0.5 * z / w, always below 1


def road_boxes(meshes, groups, trans):
    """(rows, solid hashes, lo xy, hi xy) of the instances (rows of the instance buffer) that have a road part; None when none."""
    rows, hashes, lo, hi = [], [], [], []
    for h, first, count in groups:
        mesh = meshes[h]
        if not any(effect == ROAD_EFFECT for _t, _i, _n, effect, _nm in mesh["parts"]):
            continue
        a, b = mesh["pos"].min(axis=0), mesh["pos"].max(axis=0)
        box = np.array([[x, y, z] for x in (a[0], b[0]) for y in (a[1], b[1]) for z in (a[2], b[2])], float)
        m = trans[first:first + count].astype(float).reshape(-1, 3, 4)
        at = np.einsum("nij,cj->nci", m[:, :, :3], box) + m[:, None, :, 3]          # the eight corners of every instance
        rows.append(np.arange(first, first + count))
        hashes += [h] * count
        lo.append(at[:, :, :2].min(axis=1))
        hi.append(at[:, :, :2].max(axis=1))
    if not rows:
        return None
    return np.concatenate(rows), hashes, np.concatenate(lo), np.concatenate(hi)


def road_height(gpu, eye):
    """Height of the road surface straight below the eye (the highest one below it), the last one found when there is none.
    Looked up again only when the camera has moved."""
    last = gpu.mirror_plane
    if last is not None and abs(last[0] - eye[0]) < 0.5 and abs(last[1] - eye[1]) < 0.5 and last[3] == gpu.frame_roads:
        return last[2]
    origin, down = np.asarray(eye, float), np.array([0.0, 0.0, -1.0])
    best = None
    for s in gpu.sections.values():
        if s.roads is None or s.instances is None:
            continue
        rows, hashes, lo, hi = s.roads
        for k in np.flatnonzero((lo[:, 0] <= eye[0]) & (hi[:, 0] >= eye[0]) & (lo[:, 1] <= eye[1]) & (hi[:, 1] >= eye[1])):
            mesh = gpu.meshes.get(hashes[k])
            if mesh is None:
                continue
            m = s.trans[rows[k]].astype(float).reshape(3, 4)
            try:
                back = np.linalg.inv(m[:, :3])
            except np.linalg.LinAlgError:
                continue
            t, _tri = world_pick.triangles_hit(mesh["pos"], mesh["indices"].reshape(-1, 3), back @ (origin - m[:, 3]), back @ down)
            if np.isfinite(t) and (best is None or t < best):
                best = t
    height = None if best is None else float(eye[2] - best)
    if height is None and last is not None:
        height = last[2]
    gpu.mirror_plane = None if height is None else (float(eye[0]), float(eye[1]), height, gpu.frame_roads)
    return height


def mirrored(m, height):
    """The view-projection matrix (clip = M @ point) of the scene reflected in the plane z = height, with the plane as its near plane
    so that nothing below the road is drawn."""
    flip = np.eye(4)
    flip[2, 2], flip[2, 3] = -1.0, 2.0 * height
    out = m @ flip
    out[2] = CLIP_SCALE * np.array([0.0, 0.0, 1.0, -height])
    return out


class MirroredCamera(object):
    """The camera as seen in the mirror, for what is drawn facing it (flares, particles)."""

    def __init__(self, cam):
        self.cam = cam

    def basis(self):
        eye, f, right, up = [np.array(v, float) for v in self.cam.basis()]
        flip = np.array([1.0, 1.0, -1.0])
        return eye, f * flip, right * flip, up * flip

    def __getattr__(self, name):
        return getattr(self.cam, name)
