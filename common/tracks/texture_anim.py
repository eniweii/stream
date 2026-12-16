"""Carbon texture animation, as the game plays it: UV scrolling (the scroll fields of a texture header) and frame swap
(TextureAnimPack, chunks 0x33312001 / 0x33312002 in STREAML5RA.BUN).

Rules from Hyperlinked (texture::get_scroll, effect::set_texture_animation) and the confirmed pack layout:

    scroll = scroll_of(texture)              # None when the texture does not move
    ox, oy, sx, sy = scroll_at(scroll, seconds)      # the four values of the shader constant cvTextureOffset
    anims = read_packs(data)                 # [FrameAnim]
    key = anim.shown(frame_index, seconds)   # the texture that frame slot `frame_index` displays now

The speed unit 1/4096 is Hyperlinked's (the game's own code); Ternary divides by 1024 (taken from an older game): change SPEED_UNIT if
scrolling looks four times too fast.
"""
import math
import struct

from ..chunk.find import find_chunks

HEADER_CHUNK_ID = 0x33312001
FRAMES_CHUNK_ID = 0x33312002

SCROLL_NONE, SCROLL_SMOOTH, SCROLL_SNAP, SCROLL_OFFSET_SCALE = 0, 1, 2, 3
SPEED_UNIT = 1.0 / 4096.0       # raw scroll speed -> texture widths per second
STEP_UNIT = 1.0 / 256.0         # raw time step -> seconds
OFFSET_UNIT = -1.0 / 1024.0     # raw fixed offset -> texture widths (the game negates it)
SCALE_UNIT = 1.0 / 256.0        # raw fixed scale -> factor


def scroll_of(t):
    """What a texture header says about moving: dict(kind, speed (s, t), step, offset, scale) or None."""
    kind = t.scroll_type
    if kind == SCROLL_OFFSET_SCALE:
        return dict(kind=kind, speed=(0.0, 0.0), step=0.0, offset=(t.offset_s * OFFSET_UNIT, t.offset_t * OFFSET_UNIT),
                    scale=(t.scale_s * SCALE_UNIT, t.scale_t * SCALE_UNIT))
    if kind not in (SCROLL_SMOOTH, SCROLL_SNAP) or not (t.scroll_s or t.scroll_t):
        return None
    return dict(kind=kind, speed=(t.scroll_s * SPEED_UNIT, t.scroll_t * SPEED_UNIT), step=t.scroll_step * STEP_UNIT, offset=(0.0, 0.0), scale=(0.0, 0.0))


def _fraction(x):
    return x - math.trunc(x)        # C's: keeps the sign


def scroll_at(scroll, seconds):
    """The four values the game puts into cvTextureOffset (texture::get_scroll): x, y the offset, z, w the scale of a fixed texture."""
    if scroll["kind"] == SCROLL_OFFSET_SCALE:
        return scroll["offset"] + scroll["scale"]
    t = seconds
    if scroll["kind"] == SCROLL_SNAP:
        t = float(math.trunc(t / scroll["step"])) if scroll["step"] > 0 else 0.0     # whole time steps only
    return (_fraction(t * scroll["speed"][0]), _fraction(t * scroll["speed"][1]), 0.0, 0.0)


class FrameAnim(object):
    """A TextureAnimPack: `frames` are texture keys, slot k displays frames[(int(fps * time) + k) % count]."""
    def __init__(self, name, key, fps, time_base, frames):
        self.name, self.key, self.fps, self.time_base, self.frames = name, key, fps, time_base, list(frames)
        self.slots = dict((k, i) for i, k in enumerate(self.frames))

    def shown(self, slot, seconds):
        n = len(self.frames)
        return self.frames[(int(self.fps * seconds) + slot) % n]


def read_packs(data):
    """Every TextureAnimPack of a section's bytes: a header chunk followed by its frame table (12 bytes per frame, the key first)."""
    found = [(body, size, 1) for body, size in find_chunks(data, HEADER_CHUNK_ID)] + \
            [(body, size, 2) for body, size in find_chunks(data, FRAMES_CHUNK_ID)]
    found.sort()
    out = []
    for i, (body, size, kind) in enumerate(found):
        if kind != 1 or size < 0x20 or i + 1 >= len(found) or found[i + 1][2] != 2:
            continue
        name = data[body + 0x08:body + 0x18].split(b"\0", 1)[0].decode("latin-1")
        key, count, fps, time_base = struct.unpack_from("<IBBB", data, body + 0x18)[0], data[body + 0x1C], data[body + 0x1D], data[body + 0x1E]
        fbody, fsize, _k = found[i + 1]
        count = min(count, fsize // 12)
        if count < 2 or fps == 0:
            continue
        out.append(FrameAnim(name, key, fps, time_base, [struct.unpack_from("<I", data, fbody + 12 * j)[0] for j in range(count)]))
    return out
