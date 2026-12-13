"""NIS animation: the channels of an animation bank, the skeleton pose and the skinning of the people, ported from Ternary's nis.js
(CAnimBank / PoseSQTToGlobal of SPEED2.EXE).

    ch = channel(elf, place)                    # a Channel (or None for a type that is not read), ch.length frames
    pose = rest_pose(skeleton); ch.apply(t, pose)
    world = bone_matrices(skeleton, pose, root) # (bones, 4, 4), row vectors: a bone is local @ parent
    skin = skin_matrices(skeleton, world)       # inverse bind pose @ world: what moves a vertex
    pos, nrm = skin_vertices(skin, positions, normals, weights, bones)

A pose is 12 floats a bone: scale x y z, 1, rotation x y z w, translation x y z, 1. Channels write what they animate into it.
Channel types read: 10 (DELTALERP) and 11 (DELTAQUAT) delta tables, 20 and 21 packed floats in blocks, 17 packed rotations,
15 compound. Not read: any other type (the channel is None and the bones it would move stay in the rest pose; summary says so).
"""
import math
import struct

import numpy as np

K16, K15, K8, K7 = 0.000015259022, 0.000030518509, 0.0039215689, 0.0078740157
CHARACTER_RATE = 0.5
FPS = 30
LOOP, RANGE = 0x20, 0x40


def key_of(times, frames, t):
    if not times:
        return max(0, min(t, frames - 1))
    if t < times[0]:
        return 0
    k = 0
    while k < frames - 2 and times[k + 1] <= t:
        k += 1
    return k + 1


def _times(elf, at, frames):
    if not at or frames <= 1:
        return None
    o = elf.abs(at)
    return [elf.u16(o + 2 * i) for i in range(frames - 1)]


class DeltaChannel(object):
    def __init__(self, typ, frames, indices, step, values):
        self.type, self.frames, self.length = typ, frames, frames
        self.indices, self.step, self.values = indices, step, values
        self.dofs = values.shape[1]

    def apply(self, t, pose):
        frames, step, vals = self.frames, self.step, self.values
        f = max(0, min(int(math.floor(t)), frames - 1))
        g = t - f if (f + 1 < frames and t > f) else 0.0
        for k, to in enumerate(self.indices):
            if step == 4 and g:
                a = vals[f, 4 * k:4 * k + 4].astype(np.float64)
                b = vals[f + 1, 4 * k:4 * k + 4].astype(np.float64)
                sgn = -1.0 if float(a @ b) < 0 else 1.0
                q = a + (sgn * b - a) * g
                ln = math.sqrt(float(q @ q))
                pose[to:to + 4] = q / ln if ln > 1e-6 else q
                continue
            for j in range(step):
                i = k * step + j
                pose[to + j] = vals[f, i] + (vals[f + 1, i] - vals[f, i]) * g if g else vals[f, i]


def delta_channel(elf, place, typ):
    o = elf.abs(place)
    node = elf.ptr(place[0], place[1] + 4)
    frames = elf.u16(o + 8)
    if not node:
        return None
    no = elf.abs(node)
    dofs, bits = elf.u16(no), elf.e[no + 2]
    step = 4 if typ == 11 else 1
    indices = [elf.u16(o + 10 + 2 * i) for i in range(int(math.ceil(dofs / step)))]
    head = np.frombuffer(elf.e, dtype=elf.end + "f4", count=3 * dofs, offset=no + 4).reshape(dofs, 3) if dofs else np.zeros((0, 3), np.float32)
    # the table of one dof is 12 bytes: bias, scale, first value
    bias, scale, first = head[:, 0].astype(np.float64), head[:, 1].astype(np.float64), head[:, 2].astype(np.float64)
    base = no + 4 + 12 * dofs
    rows = max(frames - 1, 0)
    try:
        if bits == 16:
            q = np.frombuffer(elf.e, dtype=elf.end + "u2", count=rows * dofs, offset=base).reshape(rows, dofs)
        elif bits == 8:
            q = np.frombuffer(elf.e, dtype=np.uint8, count=rows * dofs, offset=base).reshape(rows, dofs)
        elif bits == 4:
            rb = (dofs + 1) >> 1
            raw = np.frombuffer(elf.e, dtype=np.uint8, count=rows * rb, offset=base).reshape(rows, rb)
            q = np.empty((rows, rb * 2), np.uint8)
            q[:, 0::2], q[:, 1::2] = raw & 15, raw >> 4
            q = q[:, :dofs]
        else:
            return None
    except ValueError:
        return None
    values = np.zeros((max(frames, 1), dofs), np.float32)
    values[0] = first
    if rows:
        values[1:] = first + np.cumsum(q.astype(np.float64) * scale + bias, axis=0)
    return DeltaChannel(typ, frames, indices, step, values)


class FloatChannel(object):
    def __init__(self, typ, frames, n, comp, idx, times, values, fixed):
        self.type, self.frames, self.n, self.comp = typ, frames, n, comp
        self.idx, self.times, self.values, self.fixed = idx, times, values, fixed
        self.length = times[frames - 2] + 1 if times else frames

    def apply(self, t, pose):
        times, frames, m = self.times, self.frames, self.n * self.comp
        ti = int(math.floor(t))
        k = key_of(times, frames, ti)
        g = 0.0
        if k < frames - 1:
            g = (t - ti) if not times else (t / times[0] if k == 0 else (t - times[k - 1]) / (times[k] - times[k - 1]))
        for i in range(self.n):
            for j in range(self.comp):
                v = i * self.comp + j
                a = self.values[k, v]
                pose[self.idx[i] + j] = a + (self.values[k + 1, v] - a) * g if g > 0 else a
        for to, row in self.fixed:
            for j in range(self.comp):
                pose[to + j] = row[j]


def float_channel(elf, place, typ):
    o, e = elf.abs(place), elf.e
    comp = 3 if typ == 20 else 1
    frames, n = elf.u16(o + 12), elf.u16(o + 14)
    shift, nconst = e[o + 16], e[o + 17]
    mask = (1 << shift) - 1
    m, rec = n * comp, 12 * comp
    idx_at, time_at = elf.ptr(place[0], place[1] + 4), elf.ptr(place[0], place[1] + 8)
    idx = [elf.u16(elf.abs(idx_at) + 2 * i) for i in range(n)] if idx_at else []
    times = _times(elf, time_at, frames)
    base = o + 20 + rec * n
    block = (m * ((1 << shift) + 1) + 1) & ~1
    values = np.zeros((max(frames, 1), max(m, 1)), np.float64)
    for i in range(n):
        c = o + 20 + rec * i
        for j in range(comp):
            mn, rng = elf.f32(c + 4 * j), elf.f32(c + 4 * comp + 4 * j)
            da, db = elf.u16(c + 8 * comp + 2 * j), elf.u16(c + 10 * comp + 2 * j)
            step, start = 2 * db * rng * K16 * K8, 2 * da * rng * K16 - rng
            v = i * comp + j
            for k in range(frames):
                at, b = k & mask, base + (k >> shift) * block
                if not at:
                    values[k, v] = mn + elf.u16(b + 2 * v) * rng * K16
                else:
                    values[k, v] = values[k - 1, v] + e[b + m * (at + 1) + v] * step + start
    end = base + (frames >> shift) * block
    rem = frames & mask
    if rem:
        end = (end + m * (rem + 1) + 1) & ~1
    if not n:
        end = (end + 1) & ~1
    vals = (end + 2 * nconst + 3) & ~3
    fixed = []
    for i in range(nconst):
        fixed.append((elf.u16(end + 2 * i), [elf.f32(vals + 4 * comp * i + 4 * j) for j in range(comp)]))
    return FloatChannel(typ, frames, n, comp, idx, times, values, fixed)


def _unit(q, sign):
    x, y, z = q[0], q[1], q[2]
    ln = x * x + y * y + z * z
    if ln <= 1:
        w = math.sqrt(1 - ln)
        q[3] = -w if sign else w
    else:
        g = 1 / math.sqrt(ln)
        q[0], q[1], q[2], q[3] = x * g, y * g, z * g, 0.0


def _packed_quat(elf, o):
    a = elf.u16(o)
    q = [(a >> 1) * 2 * K15 - 1, elf.u16(o + 2) * 2 * K16 - 1, elf.u16(o + 4) * 2 * K16 - 1, 0.0]
    _unit(q, a & 1)
    return q


class QuatChannel(object):
    type = 17

    def __init__(self, frames, n, bones, times, values, fixed):
        self.frames, self.n, self.bones, self.times, self.values, self.fixed = frames, n, bones, times, values, fixed
        self.length = times[frames - 2] + 1 if times else frames

    def apply(self, t, pose):
        times, frames, n = self.times, self.frames, self.n
        ti = int(math.floor(t))
        k = key_of(times, frames, ti) if n else 0
        g = 0.0
        if k < frames - 1:
            g = (t - ti) if not times else (t / times[0] if k == 0 else (t - times[k - 1]) / (times[k] - times[k - 1]))
        for i in range(n):
            to = 12 * self.bones[i] + 4
            p = self.values[k, i]
            if g > 0:
                q = p + (self.values[k + 1, i] - p) * g
                ln = math.sqrt(float(q @ q))
                pose[to:to + 4] = q / ln if ln > 0 else q
            else:
                pose[to:to + 4] = p
        for to, q in self.fixed:
            pose[to:to + 4] = q


def quat_channel(elf, place):
    o, e = elf.abs(place), elf.e
    frames, n, nconst, shift = elf.u16(o + 4), e[o + 6], e[o + 7], e[o + 16]
    mask = (1 << shift) - 1
    time_at, bone_at = elf.ptr(place[0], place[1] + 8), elf.ptr(place[0], place[1] + 12)
    times = _times(elf, time_at, frames)
    bones = [e[elf.abs(bone_at) + i] for i in range(n)] if bone_at else []
    base = o + 18 + 12 * n
    block = (3 * n * ((1 << shift) + 1) + 1) & ~1
    values = np.zeros((max(frames, 1), max(n, 1), 4), np.float64)
    step = 2 * K16
    for i in range(n):
        c = o + 18 + 12 * i
        low = [elf.u16(c + j) * step - 1 for j in (0, 2, 4)]
        size = [elf.u16(c + j) * step for j in (6, 8, 10)]
        for k in range(frames):
            at, b = k & mask, base + (k >> shift) * block
            if not at:
                values[k, i] = _packed_quat(elf, b + 6 * i)
                continue
            p = b + 3 * n * (at + 1) + 3 * i
            was = values[k - 1, i]
            q = [was[0] + (e[p] >> 1) * size[0] * K7 + low[0], was[1] + e[p + 1] * size[1] * K8 + low[1], was[2] + e[p + 2] * size[2] * K8 + low[2], 0.0]
            _unit(q, e[p] & 1)
            values[k, i] = q
    end = base + (frames >> shift) * block
    rem = frames & mask
    if rem:
        end += 3 * n * (rem + 1)
    quats = (end + nconst + 1) & ~1
    fixed = [(12 * e[end + i] + 4, np.array(_packed_quat(elf, quats + 6 * i))) for i in range(nconst)]
    return QuatChannel(frames, n, bones, times, values, fixed)


class Compound(object):
    type = 15

    def __init__(self, kids):
        self.kids = kids
        self.length = max(k.length for k in kids)

    def apply(self, t, pose):
        for k in reversed(self.kids):
            k.apply(t, pose)


def channel(elf, place):
    """A Channel of an animation bank, or None (a type that is not read, or damaged data)."""
    o = elf.abs(place)
    typ = elf.u16(o)
    if typ in (10, 11):
        return delta_channel(elf, place, typ)
    if typ in (20, 21):
        return float_channel(elf, place, typ)
    if typ == 17:
        return quat_channel(elf, place)
    if typ != 15:
        return None
    kids = []
    for i in range(elf.u16(o + 8)):
        p = elf.ptr(place[0], place[1] + 12 + 4 * i)
        k = channel(elf, p) if p else None
        if k is not None:
            kids.append(k)
    return Compound(kids) if kids else None


# ------------------------------------------------------------------------------------------------ pose and skinning
def from_pose(p, o):
    """The 4x4 matrix (row vectors, translation in the last row) of the bone at p[o:o+12]."""
    x, y, z, w = p[o + 4], p[o + 5], p[o + 6], p[o + 7]
    xx, yy, zz, xy, xz, yz = 2 * x * x, 2 * y * y, 2 * z * z, 2 * x * y, 2 * x * z, 2 * y * z
    wx, wy, wz = 2 * w * x, 2 * w * y, 2 * w * z
    sx, sy, sz, ex = p[o], p[o + 1], p[o + 2], p[o + 3]
    return np.array([[(1 - zz - yy) * sx * ex, (xy + wz) * sx, (xz - wy) * sx, 0],
                     [(xy - wz) * sy * ex, (1 - zz - xx) * sy, (yz + wx) * sy, 0],
                     [(xz + wy) * sz * ex, (yz - wx) * sz, (1 - yy - xx) * sz, 0],
                     [p[o + 8], p[o + 9], p[o + 10], 1]], np.float64)


def rest_pose(sk):
    return np.array(sk["rest_pose"], np.float64)


def bone_matrices(sk, pose, root):
    """(bones, 4, 4) world matrices of a pose standing on root (a 4x4), bone after bone from its parent."""
    n = sk["count"]
    out = np.zeros((n, 4, 4), np.float64)
    for i in range(n):
        local = from_pose(pose, i * 12)
        par = sk["parent"][i]
        out[i] = local @ (out[par] if 0 <= par < i else root)
    return out


def skin_matrices(sk, world):
    return np.einsum("bij,bjk->bik", np.asarray(sk["inverse"], np.float64), world)


def skin_vertices(skin, positions, normals, weights, bones):
    """Move vertices by up to three bones: sum of weight * (p @ skin[bone]). bones are skeleton bone numbers (n,3)."""
    n = len(positions)
    p4 = np.concatenate([np.asarray(positions, np.float64), np.ones((n, 1))], axis=1)
    out = np.zeros((n, 3))
    nout = np.zeros((n, 3)) if normals is not None else None
    for j in range(3):
        w = weights[:, j]
        if not (w > 0).any():
            continue
        m = skin[np.clip(bones[:, j], 0, len(skin) - 1)]
        out += w[:, None] * np.einsum("ni,nij->nj", p4, m)[:, :3]
        if nout is not None:
            nout += w[:, None] * np.einsum("ni,nij->nj", np.asarray(normals, np.float64), m[:, :3, :3])
    if nout is not None:
        ln = np.linalg.norm(nout, axis=1)
        nout = nout / np.where(ln > 1e-9, ln, 1.0)[:, None]
    return out.astype(np.float32), (nout.astype(np.float32) if nout is not None else None)


def frame_of(rate, start, flags, loop_a, loop_b, length, frame):
    """The animation frame of a character at a frame of the scene (CAnimCtrl::AdvanceAnimTime): it waits `start`, plays, and
    when it reaches the end of its loop goes back by the length of the loop."""
    rate = rate or 1.0
    t = max(frame - (start * FPS / rate if start else 0), 0) * rate
    ranged = bool(flags & RANGE)
    end = loop_b * rate if ranged else length
    frm = loop_a * rate if ranged else 0
    if t <= end:
        return t
    if not (flags & LOOP) or end <= frm:
        return end
    return frm + ((t - end) % (end - frm))


def car_matrix(t_channel, q_channel, length, frame):
    """4x4 (row vectors) of a car of a scene at a scene frame: the ZPM_Car<n>_t / _q channels write the second bone of a pose."""
    p = np.zeros(24)
    p[12] = p[13] = p[14] = p[15] = p[19] = 1.0
    t = min(frame * CHARACTER_RATE, length)
    q_channel.apply(t, p)
    t_channel.apply(t, p)
    return from_pose(p, 12)
