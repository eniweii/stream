"""The things a stream-file section holds besides scenery that the viewer draws as effects. Layouts as in the scanners they are ported
from (stream/modules: emitters/fx_trigger_scan, flares/flare_scenery_scan, lights/light_pack_scan).

    triggers(data)     -> [(effect group hash, position, 3x3 rows = local axes in world space)]     chunk 0x0003BC00
    markers(data)      -> {solid hash: [(position relative to the solid's pivot, flare type, tint)]}  chunk 0x0013401A
    lights(data)       -> [dict(position, colour, size, far_start, far_end, intensity, name)]      container 0x80135000
"""
import math
import struct

from ..chunk.find import find_chunks

TRIGGERS, SOLID_HEADER, SOLID_MARKERS = 0x0003BC00, 0x00134011, 0x0013401A
SOLID = 0x80134010
LIGHT_PACK, LIGHT_LIST = 0x80135000, 0x00135003
LAMPPOST, CATSEYE_ORANGE, SUN_FLARE = 13, 14, 21
FLARE_UNIDIRECTIONAL = (17, 18, 19, 29)


def flare_type(iparam, fparam):
    if fparam <= 0.0:
        return LAMPPOST if iparam == 6 else CATSEYE_ORANGE + iparam
    return SUN_FLARE + int(fparam)


def triggers(data):
    out = []
    for body, size in find_chunks(data, TRIGGERS):
        if size < 0x18:
            continue
        count = struct.unpack_from('<i', data, body + 0x10)[0]
        for i in range(max(0, min(count, (size - 0x18) // 0x50))):
            p = body + 0x18 + i * 0x50
            m = struct.unpack_from('<16f', data, p + 0x10)
            pos = m[12:15]
            if all(math.isfinite(v) and abs(v) <= 1e6 for v in pos):
                out.append((struct.unpack_from('<I', data, p)[0], pos, (m[0:3], m[4:7], m[8:11])))
    return out


def _aligned(body, size):
    start = (body + 15) & ~15
    return start, size - (start - body)


def markers(data):
    """A solid's markers are chunks inside its own container (0x80134010), beside its header."""
    out = {}
    for body, size in find_chunks(data, SOLID):
        found = find_chunks(data, SOLID_MARKERS, body, body + size)
        head = find_chunks(data, SOLID_HEADER, body, body + size)
        if not found or not head:
            continue
        p, n = _aligned(*head[0])
        if n < 0xA0:
            continue
        key, pivot = struct.unpack_from('<I', data, p + 0x10)[0], struct.unpack_from('<3f', data, p + 0x70)
        rows = []
        for mbody, msize in found:
            p, n = _aligned(mbody, msize)
            if n % 0x50:
                continue
            for q in range(p, p + n, 0x50):
                iparam, fparam = struct.unpack_from('<if', data, q + 4)
                pos = struct.unpack_from('<3f', data, q + 0x10 + 48)
                if all(math.isfinite(v) and abs(v) < 1e7 for v in pos + (fparam,)):
                    rows.append((tuple(a - b for a, b in zip(pos, pivot)), flare_type(iparam, fparam), bytes(data[q + 0x0C:q + 0x10])))
        if rows:
            out[key] = rows
    return out


def lights(data):
    out = []
    for body, size in find_chunks(data, LIGHT_LIST):
        p, n = _aligned(body, size)
        for q in range(p, p + n - 0x5F, 0x60):
            pos = struct.unpack_from('<3f', data, q + 0x10)
            size_, = struct.unpack_from('<f', data, q + 0x1C)
            intensity, far_start, far_end = struct.unpack_from('<3f', data, q + 0x2C)
            name_hash, = struct.unpack_from('<I', data, q)
            exclude_hash, = struct.unpack_from('<I', data, q + 0x08)
            falloff, section = struct.unpack_from('<fh', data, q + 0x38)
            out.append(dict(name_hash=name_hash, type=data[q + 0x04], exclude_hash=exclude_hash,
                            direction=struct.unpack_from('<3f', data, q + 0x20), falloff=falloff, section=section,
                            position=pos, colour=bytes(data[q + 0x0C:q + 0x10]), size=size_, intensity=intensity, far_start=far_start,
                            far_end=far_end, name=data[q + 0x3E:q + 0x60].split(b'\0', 1)[0].decode('latin-1')))
    return out
