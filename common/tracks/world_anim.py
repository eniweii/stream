"""Carbon scenery motion (world_anim, chunks 0x37220 to 0x37270 in STREAML5RA.BUN): the searchlights, flags, signs and the planes.

Ported from WorldAnimReader.cs and WorldAnimNode.cs (NFS-ModTools, test branch), same names and the same rules:

    bank = read(data)                       # WorldAnimBank: every rt_node of a section's bytes, library / parent motion resolved
    node = bank.by_guid.get(instance.scenery_guid)
    rows = node.rows()                      # (frames, 12): the instance transforms of the clip, at BASE_FRAME_RATE
    node.row_at(seconds) -> 12 floats       # the same layout as world_data's instance transforms

A node owns authored frames (KeyFrameCount > 0, section 2600) or is procedural (section 2400): a spin around one local axis, a full
turn when InitialAngle is 0, else a swing +-InitialAngle with a pause at each end. The baked matrix is (spin * Transform), the node's
own matrix, and it replaces the instance's matrix, as the Collada export does. Parent trees are not composed (the export does not
either). Row vectors: v' = v * M, translation in the fourth row.
"""
import math
import struct

import numpy as np

from ..chunk.find import find_chunks

HEADER_CHUNK_ID = 0x00037220
FRAMES_CHUNK_ID = 0x00037240
RTNODE_CHUNK_ID = 0x00037250
COUNTS_CHUNK_ID = 0x00037260
ENDPTR_CHUNK_ID = 0x00037270

SENTINEL = 0x11111111
BASE_FRAME_RATE = 30.0      # confirmed from MW source (WorldAnimCtrl)
PAUSE_SECONDS = 0.1         # hold at each swing end: a visual approximation from footage, not a decoded value
FRAME_ALIGNMENT = 0x10
# 16 floats of Transform, Key, ParentIndex, TimeScale, Flags, pad, SolidKey0..2, SmackableKey, SceneryGuid, RotationSpeedX..Z, SectionNumber,
# KeyFrameCount, Bits, InitialAngle, Unknown0x6E, UseParentFrames, pad, pad
RTNODE = struct.Struct("<16f I b B B B 3I I I 3h H I I h H B B h")


class WorldAnimNode(object):
    def __init__(self):
        self.key = 0
        self.parent_index = 0
        self.time_scale = 0         # raw byte; byte / 16 is the factor (16 = 1.0 in every sample so far)
        self.is_library_anim = self.use_library_anim = self.use_parent_anim = self.use_parent_frames = False
        self.tree_start_index = 0
        self.solid_keys = (0, 0, 0)
        self.smackable_key = 0
        self.scenery_guid = 0
        self.rotation_speed = [0, 0, 0]     # degrees per second per local axis
        self.section_number = 0
        self.key_frame_count = 0
        self.is_looping = self.is_ping_pong = False
        self.initial_angle = 0
        self.transform = np.eye(4)
        self.frames = None                  # (n, 4, 4) when the node owns authored frames
        self._rows = None

    @property
    def time_scale_factor(self):
        return self.time_scale / 16.0

    def rows(self):
        """(n, 12) transforms of the clip (authored frames, or baked for a procedural node), or None for a static node."""
        if self._rows is None:
            frames = self.get_or_bake_frames()
            self._rows = np.zeros((0, 12), np.float32) if frames is None else np.ascontiguousarray(
                np.asarray(frames, np.float64)[:, :, :3].transpose(0, 2, 1).reshape(len(frames), 12), np.float32)
        return self._rows if len(self._rows) else None

    def row_at(self, seconds):
        """The clip looped at BASE_FRAME_RATE, linear between frames (the Collada sampler is LINEAR). None for a static node."""
        rows = self.rows()
        if rows is None:
            return None
        pos = (seconds * BASE_FRAME_RATE) % len(rows)
        i = int(pos)
        f = pos - i
        if f > 0.0 and i + 1 < len(rows):
            return rows[i] + (rows[i + 1] - rows[i]) * np.float32(f)
        return rows[i]

    def get_or_bake_frames(self):
        if self.key_frame_count > 0 and self.frames is not None and len(self.frames):
            return self.frames
        axis_index = next((i for i, s in enumerate(self.rotation_speed) if s != 0), -1)
        if axis_index < 0:
            return None                     # static node: nothing to animate
        degrees_per_second = abs(self.rotation_speed[axis_index] * self.time_scale_factor)
        if degrees_per_second == 0:
            return None
        axis = [(1, 0, 0), (0, 1, 0), (0, 0, 1)][axis_index]
        if self.initial_angle == 0:
            return self.bake_full_rotation(axis, degrees_per_second)
        return self.bake_bounded_swing(axis, degrees_per_second, abs(float(self.initial_angle)))

    def bake_full_rotation(self, axis, degrees_per_second):
        period_seconds = 360.0 / degrees_per_second
        frame_count = max(2, int(round(period_seconds * BASE_FRAME_RATE)))
        baked = []
        for i in range(frame_count):
            time_seconds = i / BASE_FRAME_RATE
            angle_radians = degrees_per_second * time_seconds * (math.pi / 180.0)
            baked.append(create_from_axis_angle(axis, angle_radians) @ self.transform)
        return np.array(baked)

    def bake_bounded_swing(self, axis, degrees_per_second, amplitude_degrees):
        # RotationSpeed is the swing's peak (zero-crossing) angular velocity of a sine: amplitude * omega = degrees per second
        omega = degrees_per_second / amplitude_degrees
        quarter_period_seconds = (math.pi / 2.0) / omega
        total_cycle_seconds = 4.0 * quarter_period_seconds + 2.0 * PAUSE_SECONDS
        frame_count = max(4, int(round(total_cycle_seconds * BASE_FRAME_RATE)))
        baked = []
        for i in range(frame_count):
            real_time = i / BASE_FRAME_RATE
            phase_time = real_time_to_phase_time(real_time, quarter_period_seconds, PAUSE_SECONDS)
            angle_radians = amplitude_degrees * math.sin(omega * phase_time) * (math.pi / 180.0)
            baked.append(create_from_axis_angle(axis, angle_radians) @ self.transform)
        return np.array(baked)


def real_time_to_phase_time(t, quarter_period, pause):
    """Elapsed time within one swing to the time fed into sin(omega * time): the same, except frozen for `pause` after each end."""
    t1 = quarter_period             # reach +angle
    t2 = t1 + pause                 # pause at +angle ends
    t3 = t2 + quarter_period        # back through 0
    t4 = t3 + quarter_period        # reach -angle
    t5 = t4 + pause                 # pause at -angle ends
    if t <= t1:
        return t
    if t <= t2:
        return quarter_period
    if t <= t3:
        return quarter_period + (t - t2)
    if t <= t4:
        return 2 * quarter_period + (t - t3)
    if t <= t5:
        return 3 * quarter_period
    return 3 * quarter_period + (t - t5)


def create_from_axis_angle(axis, angle):
    """System.Numerics.Matrix4x4.CreateFromAxisAngle (row vectors)."""
    x, y, z = axis
    c, s = math.cos(angle), math.sin(angle)
    xx, yy, zz, xy, xz, yz = x * x, y * y, z * z, x * y, x * z, y * z
    return np.array([
        [xx + c * (1 - xx), xy - c * xy + s * z, xz - c * xz - s * y, 0.0],
        [xy - c * xy - s * z, yy + c * (1 - yy), yz - c * yz + s * x, 0.0],
        [xz - c * xz + s * y, yz - c * yz - s * x, zz + c * (1 - zz), 0.0],
        [0.0, 0.0, 0.0, 1.0]])


class WorldAnimBank(object):
    def __init__(self, nodes=()):
        self.nodes = list(nodes)
        resolve_library_and_parent_animations(self.nodes)
        self.by_guid = {}
        for n in self.nodes:
            if n.scenery_guid and n.scenery_guid not in self.by_guid:       # a duplicate guid is not expected: the first wins
                self.by_guid[n.scenery_guid] = n


def resolve_library_and_parent_animations(nodes):
    """world_anim::loader (Hyperlinked): a UseLibraryAnim node's own RotationSpeed / InitialAngle are overwritten with the matched
    library node's; UseParentAnim does the same from tree->nodes[ParentIndex], gated on UseParentFrames. The library tree is found by
    its first node's Key against SolidKeys[0] or [1]: a global Key lookup here, preferring an IsLibraryAnim source."""
    by_key = {}
    for n in nodes:
        existing = by_key.get(n.key)
        if existing is None or (not existing.is_library_anim and n.is_library_anim):
            by_key[n.key] = n
    for node in nodes:
        if node.use_library_anim:
            source = None
            if node.solid_keys[0]:
                source = by_key.get(node.solid_keys[0])
            if source is None and node.solid_keys[1]:
                source = by_key.get(node.solid_keys[1])
            if source is not None:
                node.rotation_speed = list(source.rotation_speed)
                node.initial_angle = source.initial_angle
        elif node.use_parent_anim and node.use_parent_frames:
            parent_index = node.tree_start_index + node.parent_index
            if node.parent_index >= 0 and parent_index < len(nodes):
                node.rotation_speed = list(nodes[parent_index].rotation_speed)
                node.initial_angle = nodes[parent_index].initial_angle
        node._rows = None


def read_nodes(data):
    """The nodes of a section's bytes, in file order, not yet resolved (see WorldAnimBank). A counts chunk starts a tree."""
    chunks = []
    for cid in (COUNTS_CHUNK_ID, RTNODE_CHUNK_ID, FRAMES_CHUNK_ID):
        chunks += [(body, size, cid) for body, size in find_chunks(data, cid)]
    chunks.sort()
    nodes, tree_start, pending = [], 0, None
    for body, size, cid in chunks:
        if cid == COUNTS_CHUNK_ID:
            tree_start = len(nodes)
        elif cid == RTNODE_CHUNK_ID:
            pending = None
            if size < 4 or struct.unpack_from("<I", data, body)[0] != SENTINEL or size < 4 + RTNODE.size:
                continue
            raw = RTNODE.unpack_from(data, body + 4)
            node = WorldAnimNode()
            node.transform = np.array(raw[:16], np.float64).reshape(4, 4)
            (node.key, node.parent_index, node.time_scale, flags, _pad, k0, k1, k2, node.smackable_key, node.scenery_guid,
             rx, ry, rz, node.section_number, node.key_frame_count, bits, node.initial_angle, _unknown, use_parent_frames) = raw[16:35]
            node.is_library_anim, node.use_library_anim, node.use_parent_anim = bool(flags & 1), bool(flags & 2), bool(flags & 4)
            node.use_parent_frames = bool(use_parent_frames)
            node.tree_start_index = tree_start
            node.solid_keys = (k0, k1, k2)
            node.rotation_speed = [rx, ry, rz]
            node.is_ping_pong, node.is_looping = bool(bits & 0x40000000), bool(bits & 0x80000000)
            nodes.append(node)
            # only a node that owns authored frames is followed by their chunk: library / parent motion is borrowed
            pending = node if node.key_frame_count > 0 and not node.use_library_anim and not node.use_parent_anim else None
        elif cid == FRAMES_CHUNK_ID and pending is not None:
            node, pending = pending, None
            count = node.key_frame_count
            padding = size - count * 64         # world_anim_frames is aligned to 0x10 inside the chunk (block->aligned_data(0x10))
            if not 0 <= padding < FRAME_ALIGNMENT:
                continue                        # the layout does not fit: the node stays static
            node.frames = np.frombuffer(data, "<f4", count * 16, body + padding).reshape(count, 4, 4).astype(np.float64)
    return nodes
