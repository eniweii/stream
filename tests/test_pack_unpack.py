import _paths  # noqa: F401
import pathlib
import random
import struct
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

from common.pack import unpack as U  # noqa: E402
from common.tpk import reader  # noqa: E402


def head(magic, ver, ulen, plen, flag=0):
    return magic + bytes([ver, 0x10]) + struct.pack("<HII", flag, ulen, plen)


# Test encoders (the game's packers are not ported, only these small ones to make streams for the unpackers).
# tokens: ("lit", byte) | ("copy", distance, length)
def tokens_for(data, rnd, max_dist, max_len):
    """Cut data into literals and copies (a copy is used where the bytes really repeat)."""
    toks, i = [], 0
    while i < len(data):
        best = (0, 0)
        for dist in range(1, min(i, max_dist) + 1):
            n = 0
            while n < max_len and i + n < len(data) and data[i + n - dist] == data[i + n] if i + n - dist >= 0 else False:
                n += 1
            if n > best[1]:
                best = (dist, n)
        if best[1] >= 3 and rnd.random() < 0.8:
            toks.append(("copy", best[0], best[1]))
            i += best[1]
        else:
            toks.append(("lit", data[i]))
            i += 1
    return toks


def comp_encode(data, rnd):
    toks = tokens_for(data, rnd, 4095, 18)
    body = bytearray()
    for g in range(0, len(toks), 16):
        group = toks[g:g + 16]
        flags = sum((t[0] == "copy") << k for k, t in enumerate(group))
        body += struct.pack("<H", flags)
        for t in group:
            body += bytes([t[1]]) if t[0] == "lit" else bytes([((t[1] >> 4) & 0xF0) | (t[2] - 3), t[1] & 0xFF])
    return head(b"COMP", 1, len(data), 16 + len(body)) + bytes(body)


def jdlz_encode(data, rnd):
    ops = tokens_for(data, rnd, 2064, 34)
    ops = [(o[0], o[1], min(o[2], 4098)) if o[0] == "copy" else o for o in ops]
    out, f1, f2, i = bytearray(), 1, 1, 0
    while i < len(ops):
        if f1 == 1:
            bits = sum((t[0] == "copy") << k for k, t in enumerate(ops[i:i + 8]))
            out.append(bits)
            f1 = bits | 0x100
        if f2 == 1:
            copies = [t for t in ops[i:] if t[0] == "copy"][:8]
            bits = sum((t[1] <= 16) << k for k, t in enumerate(copies))
            out.append(bits)
            f2 = bits | 0x100
        t = ops[i]
        if t[0] == "copy":
            _, dist, ln = t
            if f2 & 1:
                out += bytes([(((ln - 3) >> 8) << 4) | (dist - 1), (ln - 3) & 0xFF])
            else:
                tm = dist - 17
                out += bytes([((tm >> 3) & 0xE0) | (ln - 3), tm & 0xFF])
            f2 >>= 1
        else:
            out.append(t[1])
        f1 >>= 1
        i += 1
    return head(b"JDLZ", 2, len(data), 16 + len(out)) + bytes(out)


def refpack_encode(data, rnd):
    toks = tokens_for(data, rnd, 1024, 10)
    out, lits = bytearray(), bytearray()

    def flush_lits(keep):
        while len(lits) - keep >= 4:
            n = min((len(lits) - keep) // 4 * 4, 112)
            out.append(0xE0 + ((n - 4) >> 2))
            out.extend(lits[:n])
            del lits[:n]
    for t in toks:
        if t[0] == "lit":
            lits.append(t[1])
        else:
            flush_lits(0)
            r = len(lits)
            _, back, ln = t
            out.append((((back - 1) >> 3) & 0x60) | ((ln - 3) << 2) | r)
            out.append((back - 1) & 0xFF)
            out.extend(lits)
            lits.clear()
    flush_lits(0)
    out.append(0xFC | len(lits))
    out.extend(lits)
    stream = bytes([0, 0xFB]) + len(data).to_bytes(3, "big") + bytes(out)
    return head(b"RFPK", 1, len(data), 16 + len(stream)) + stream


def sample(rnd, n):
    base = bytes(rnd.randrange(256) for _ in range(40))
    out = bytearray()
    while len(out) < n:
        out += rnd.choice([base[rnd.randrange(30):][:rnd.randrange(3, 30)], bytes([rnd.randrange(256)]) * rnd.randrange(1, 12), bytes(rnd.randrange(256) for _ in range(rnd.randrange(1, 9)))])
    return bytes(out[:n])


class UnpackTests(unittest.TestCase):
    def roundtrip(self, enc, name):
        rnd = random.Random(5)
        for n in (0, 1, 7, 100, 3000):
            data = sample(rnd, n)
            blob = enc(data, rnd)
            self.assertEqual(U.packer(blob), name)
            self.assertEqual(U.unpack(blob), data, "%s n=%d" % (name, n))

    def test_comp(self):
        self.roundtrip(comp_encode, "COMP")

    def test_jdlz(self):
        self.roundtrip(jdlz_encode, "JDLZ")

    def test_refpack(self):
        self.roundtrip(refpack_encode, "RFPK")

    def test_comp_stored_and_raww(self):
        raw = b"hello world"
        self.assertEqual(U.unpack(head(b"COMP", 1, len(raw), 16 + len(raw), 1) + raw), raw)
        self.assertEqual(U.unpack(b"RAWW" + bytes(12) + raw), raw)
        self.assertEqual(U.unpack(b"plain data, not packed"), b"plain data, not packed")

    def test_blocks(self):
        rnd = random.Random(9)
        a, b = sample(rnd, 500), sample(rnd, 300)
        ba, bb = jdlz_encode(a, rnd), refpack_encode(b, rnd)
        blk = lambda blob, at, ulen: struct.pack("<IIIIII", 0x55441122, ulen, 24 + len(blob), at, 0, 0) + blob
        body = blk(ba, 0, len(a)) + blk(bb, len(a), len(b))
        self.assertEqual(U.unpack(struct.pack("<IIII", 0x66113388, len(a) + len(b), len(body), 2) + body), a + b)
        self.assertEqual(U.blocks(body), a + b)

    def test_damaged_data_is_an_error(self):
        with self.assertRaises(ValueError):
            U.unpack(head(b"RFPK", 1, 10, 20) + bytes([0, 0x00]))
        with self.assertRaises(ValueError):
            U.jdlz(head(b"JDLZ", 2, 50, 20) + bytes([0x01, 0x01, 0x00, 0x05]))   # a copy first, from before the start


def compressed_pack(blobs_for, keys, name=b"TESTPACK"):
    """A Carbon PC pack whose textures are all 4x4 DXT1 squares in compressed slots (the slot ends in header + 0x18 record)."""
    def chunk(cid, body):
        return struct.pack("<II", cid, len(body)) + body
    slots, data_parts = [], []
    # layout: pack head (8) | info chunk | data chunk
    hdr = bytearray(0x60)
    struct.pack_into("<i", hdr, 0, 8)
    hdr[4:4 + len(name)] = name
    info_body = chunk(0x33310001, bytes(8) + bytes(hdr))      # 8 bytes so the head lands on the 16 byte alignment seen from the pack start
    key_body = b"".join(struct.pack("<II", k, 0) for k in keys)
    slot_len = 24 * len(keys)
    info = chunk(0xB3310000, info_body + chunk(0x33310002, key_body) + chunk(0x33310003, bytes(slot_len)))
    pos = 8 + len(info) + 8 + 8       # pack head, info chunk, data chunk head, sub chunk head
    sub = bytearray()
    for k, colour in zip(keys, blobs_for):
        raw = struct.pack("<HHI", colour, colour, 0) + b"\0" * 0
        raw = raw[:8]
        h = bytearray(0x7C)
        struct.pack_into("<I", h, 0x0C, k)
        struct.pack_into("<iiii", h, 0x14, 0, 0, 8, 0)
        struct.pack_into("<hh", h, 0x28, 4, 4)
        h[0x2E], h[0x32] = 34, 1
        nm = b"TEX_%08X" % k
        h[0x58] = len(nm) + 1
        h[0x59:0x59 + len(nm)] = nm
        full = raw + bytes(h) + bytes(0x18)
        blob = head(b"COMP", 1, len(full), 16 + len(full), 1) + full
        slots.append((k, pos + len(sub) - 0, len(blob), len(full)))
        sub += blob
    slot_bytes = b"".join(struct.pack("<IiiIII", k, off - 0, enc, dec, 0, 0) for k, off, enc, dec in slots)
    slot_bytes = bytearray(slot_bytes)
    info = chunk(0xB3310000, info_body + chunk(0x33310002, key_body) + chunk(0x33310003, bytes(slot_bytes)))
    data = chunk(0xB3320000, chunk(0x33320001, bytes(sub)))
    body = info + data
    return struct.pack("<II", 0xB3300000, len(body)) + body, slots


class CompressedPackTests(unittest.TestCase):
    def test_slots_unpack_and_decode(self):
        keys = [0x11111111, 0x22222222]
        pack, slots = compressed_pack([0xF800, 0x001F], keys)
        # slot offsets are measured from the pack start: they were computed for the pack head of 8 bytes
        packs = reader.find(pack)
        self.assertEqual(len(packs), 1)
        p = packs[0]
        self.assertEqual((p.version, p.name, p.compressed), (8, "TESTPACK", True))
        tex = p.textures()
        self.assertEqual([t.key for t in tex], keys)
        self.assertEqual([t.problem for t in tex], ["", ""])
        self.assertEqual((tex[0].w, tex[0].h, tex[0].format_name, tex[0].name), (4, 4, "DXT1", "TEX_11111111"))
        w, h, rgba = reader.decode(tex[0])
        self.assertEqual(tuple(rgba[:4]), (255, 0, 0, 255))
        self.assertEqual(tuple(reader.decode(tex[1])[2][:4]), (0, 0, 255, 255))


if __name__ == "__main__":
    unittest.main()
