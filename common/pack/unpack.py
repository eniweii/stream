"""The packers of the Black Box games, ported from Ternary's core.js (the unpackers; there are no packers here).

    unpack(data)        -> bytes   JDLZ, HUFF, COMP, RAWW, RFPK and block files are unpacked, anything else is returned as it is
    packer(data, o=0)   -> 'JDLZ' | 'HUFF' | 'COMP' | 'RFPK' | 'blocks' | ''
    unpack_at(data, o)  -> bytes   the packed blob starting at o (its packed length is in its header)

Every packed blob has a 16 byte head: magic, version, 0x10, u16 flags, u32 unpacked length, u32 packed length.
    JDLZ  'JDLZ' 02   LZ with two flag bytes (PC games from Underground 2 on, consoles)
    HUFF  'HUFF' 01   EA Huffman with a run-length escape (SPEED2.EXE sub_573840)
    COMP  'COMP' 01   the packer before JDLZ (Underground 1 PS2 demos)
    RFPK  'RFPK' 01   EA RefPack under the common head (Undercover on PC and Xbox 360)
    blocks            0x66113388 file head, blocks 0x55441122 of up to 32 KB each (World, Carbon on PC)
Errors are ValueError with the packer's name, never silent.
"""
import struct

STRICT = True       # False copies the way Ternary's JavaScript does: a copy from before the start reads zeros (damaged data only)
BLOCKS, BLOCK = 0x66113388, 0x55441122


def _u32(d, o):
    return struct.unpack_from("<I", d, o)[0]


def _u16(d, o):
    return struct.unpack_from("<H", d, o)[0]


def _magic(d, m, o=0):
    return len(d) >= o + 16 and bytes(d[o:o + 4]) == m


def is_jdlz(d, o=0):
    return _magic(d, b"JDLZ", o) and d[o + 4] == 0x02


def is_huff(d, o=0):
    return _magic(d, b"HUFF", o) and d[o + 4] == 0x01


def is_comp(d, o=0):
    return _magic(d, b"COMP", o) and d[o + 4] == 0x01


def is_rfpk(d, o=0):
    return _magic(d, b"RFPK", o) and d[o + 4] == 0x01


def is_blocks(d, o=0):
    return len(d) >= o + 16 and _u32(d, o) == BLOCKS


def is_block(d, o=0):
    return len(d) >= o + 24 and _u32(d, o) == BLOCK


def is_raww(d):
    return len(d) >= 16 and bytes(d[:4]) == b"RAWW"


def packer(d, o=0):
    if is_jdlz(d, o):
        return "JDLZ"
    if is_huff(d, o):
        return "HUFF"
    if is_comp(d, o):
        return "COMP"
    if is_blocks(d, o):
        return "blocks"
    if is_rfpk(d, o):
        return "RFPK"
    return ""


def is_packed(d, o=0):
    return bool(packer(d, o))


def _copy(out, op, frm, n):
    """out[op:op+n] = out[frm:frm+n] with the overlap of an LZ copy (the bytes just written are copied again)."""
    if frm < 0:
        for i in range(n):
            out[op + i] = out[frm + i] if frm + i >= 0 else 0
    elif op - frm >= n:
        out[op:op + n] = out[frm:frm + n]
    else:
        for i in range(n):
            out[op + i] = out[frm + i]


def jdlz(d):
    out_len = _u32(d, 8)
    out = bytearray(out_len)
    flags1 = flags2 = 1
    ip, op, n = 16, 0, len(d)
    while ip < n and op < out_len:
        if flags1 == 1:
            flags1 = d[ip] | 0x100
            ip += 1
        if flags2 == 1:
            flags2 = d[ip] | 0x100
            ip += 1
        if flags1 & 1:
            if flags2 & 1:                       # short distance (1..16)
                length = (d[ip + 1] | ((d[ip] & 0xF0) << 4)) + 3
                t = (d[ip] & 0x0F) + 1
            else:                                # long distance (17..2064)
                t = (d[ip + 1] | ((d[ip] & 0xE0) << 3)) + 17
                length = (d[ip] & 0x1F) + 3
            ip += 2
            if op + length > out_len:
                length = out_len - op
            if op - t < 0 and STRICT:
                raise ValueError("JDLZ: a copy from before the start")
            _copy(out, op, op - t, length)
            op += length
            flags2 >>= 1
        elif op < out_len:
            out[op] = d[ip]
            op += 1
            ip += 1
        flags1 >>= 1
    return bytes(out)


def comp(d):
    out_len = _u32(d, 8)
    end = min(len(d), _u32(d, 12))
    if _u16(d, 6) == 1:
        return bytes(d[16:end])
    out = bytearray(out_len)
    ip, op, flags = 16, 0, 1
    while ip < end and op < out_len:
        if flags == 1:
            flags = d[ip] | (d[ip + 1] << 8) | 0x10000
            ip += 2
            if ip >= end:
                break
        if flags & 1:
            b0, b1 = d[ip], d[ip + 1]
            ip += 2
            n = (b0 & 0x0F) + 3
            frm = op - (((b0 & 0xF0) << 4) | b1)
            if frm < 0:
                raise ValueError("COMP: a copy from before the start")
            n = min(n, out_len - op)
            _copy(out, op, frm, n)
            op += n
        else:
            out[op] = d[ip]
            op += 1
            ip += 1
        flags >>= 1
    if op != out_len:
        raise ValueError("COMP: decoded %d bytes, header says %d" % (op, out_len))
    return bytes(out)


def refpack(d, o=16):
    flags = d[o]
    if d[o + 1] != 0xFB:
        raise ValueError("RFPK: no RefPack stream")
    wide = 4 if flags & 0x80 else 3
    ip = o + 2 + (wide if flags & 1 else 0)
    out_len = 0
    for _ in range(wide):
        out_len = out_len * 256 + d[ip]
        ip += 1
    out = bytearray(out_len)
    n, op = len(d), 0
    while ip < n:
        b0 = d[ip]
        if b0 < 0x80:
            lit, ln, back = b0 & 3, ((b0 & 0x1C) >> 2) + 3, ((b0 & 0x60) << 3) + d[ip + 1] + 1
            ip += 2
        elif b0 < 0xC0:
            lit, ln, back = d[ip + 1] >> 6, (b0 & 0x3F) + 4, ((d[ip + 1] & 0x3F) << 8) + d[ip + 2] + 1
            ip += 3
        elif b0 < 0xE0:
            lit, ln, back = b0 & 3, ((b0 & 0x0C) << 6) + d[ip + 3] + 5, ((b0 & 0x10) << 12) + (d[ip + 1] << 8) + d[ip + 2] + 1
            ip += 4
        elif b0 < 0xFC:
            lit, ln, back = ((b0 & 0x1F) << 2) + 4, 0, 0
            ip += 1
        else:
            lit, ln, back = b0 & 3, -1, 0
            ip += 1
        if op + lit > out_len:
            lit = out_len - op
        chunk = d[ip:ip + lit]
        out[op:op + len(chunk)] = chunk
        op += lit
        ip += lit
        if ln < 0:
            break
        if ln:
            if back > op:
                raise ValueError("RFPK: a copy from before the start")
            if op + ln > out_len:
                ln = out_len - op
            _copy(out, op, op - back, ln)
            op += ln
    if op != out_len:
        raise ValueError("RFPK: decoded %d bytes, header says %d" % (op, out_len))
    return bytes(out)


class _Bits(object):
    """The bit reader of HUFF: a buffer that is filled a byte at a time (reads past the end give zeros)."""
    def __init__(self, d):
        self.d, self.pos, self.buf, self.nb = d, 16, 0, 0

    def fill(self, need):
        while self.nb < need:
            self.buf = (self.buf << 8) | (self.d[self.pos] if self.pos < len(self.d) else 0)
            self.pos += 1
            self.nb += 8

    def peek(self, k):
        if self.nb < k:
            self.fill(k)
        return (self.buf >> (self.nb - k)) & ((1 << k) - 1)

    def get(self, k):
        if k == 0:
            return 0
        if k > 16:
            hi = self.get(k - 16)
            return hi * 65536 + self.get(16)
        if self.nb < k:
            self.fill(k)
        self.nb -= k
        v = (self.buf >> self.nb) & ((1 << k) - 1)
        self.buf &= (1 << self.nb) - 1
        return v

    def getnum(self):
        if self.peek(1):
            return self.get(3) - 4
        if self.peek(16):
            z = 1
            while not (self.peek(z + 1) & 1):
                z += 1
                if z > 40:
                    raise ValueError("HUFF: bad number in the code table")
            self.get(z + 1)
            bits = 2 + z
        else:
            bits = 2
            while True:
                bits += 1
                if self.get(1):
                    break
                if bits > 40:
                    raise ValueError("HUFF: bad number in the code table")
        return self.get(bits) + 2 ** bits - 4


def huff(d):
    n = len(d)
    r = _Bits(d)
    typ = r.get(16)
    if typ & 0x8000:
        if typ & 0x100:
            r.get(32)
        ulen = r.get(32)
    else:
        if typ & 0x100:
            r.get(24)
        ulen = r.get(24)
    typ &= ~0x100
    clue = r.get(8)
    count, limit, base = [0] * 40, [0] * 40, [0] * 40
    numbits, code, total = 1, 0, 0
    while True:
        base[numbits] = 2 * code - total
        cnt = r.getnum()
        count[numbits] = cnt
        nxt = 2 * code + cnt
        total += cnt
        lim = ((nxt * 2 ** (16 - numbits) if numbits <= 16 else 0) & 0xFFFF) if cnt else 0
        limit[numbits] = lim
        numbits += 1
        if cnt and not lim:
            break
        if numbits >= 39:
            raise ValueError("HUFF: bad code table")
        code = nxt
    mostbits = numbits - 1
    limit[mostbits] = 0xFFFFFFFF
    used = bytearray(256)
    symbols = bytearray(total)
    sym = 0xFF
    for i in range(total):
        skip = r.getnum() + 1
        for _ in range(256 * (max(skip, 1) + 1)):
            sym = (sym + 1) & 0xFF
            if not used[sym]:
                skip -= 1
                if not skip:
                    break
        else:
            raise ValueError("HUFF: bad symbol table")
        used[sym] = 1
        symbols[i] = sym
    qlen, qsym = [64] * 256, [0] * 256
    clue_len, si, at = 0, 0, 0
    for b in range(1, min(mostbits, 8) + 1):
        span = 1 << (8 - b)
        for _ in range(count[b]):
            s = symbols[si]
            si += 1
            ln = b
            if s == clue:
                clue_len, ln = b, 96
            for k in range(at, at + span):
                qlen[k], qsym[k] = ln, s
            at += span
    out = bytearray()
    while True:
        if r.pos > n + 64 or len(out) > max(ulen, 0) + 65536:
            raise ValueError("HUFF: ran past the data")
        p = r.peek(8)
        ln = qlen[p]
        if ln <= 8:
            r.get(ln)
            out.append(qsym[p])
            continue
        if ln == 96:
            b = clue_len
        else:
            top = r.peek(16)
            b = 9
            while top >= limit[b]:
                b += 1
        s = symbols[r.get(b) - base[b]]
        if s != clue:
            out.append(s)
            continue
        k = r.getnum()
        if k:
            prev = out[-1]
            out.extend(bytes([prev]) * k)
            continue
        if r.get(1):
            break
        out.append(r.get(8))
        if r.pos > n + 64:
            raise ValueError("HUFF: ran past the data")
    # (the loop above ends at the end marker; a damaged stream that never reaches it is stopped below)
    if typ in (0x32FB, 0xB2FB):
        acc = 0
        for i in range(len(out)):
            acc = (acc + out[i]) & 0xFF
            out[i] = acc
    elif typ in (0x34FB, 0xB4FB):
        a = b2 = 0
        for i in range(len(out)):
            a = (a + out[i]) & 0xFF
            b2 = (b2 + a) & 0xFF
            out[i] = b2
    if len(out) != ulen:
        raise ValueError("HUFF: decoded %d bytes, header says %d" % (len(out), ulen))
    return bytes(out)


def block_run(d, start, end, total):
    out = bytearray(total)
    p = start
    while p + 24 <= end and is_block(d, p):
        size, at = _u32(d, p + 8), _u32(d, p + 12)
        if size < 24 or p + size > len(d):
            break
        raw = unpack(d[p + 24:p + size])
        if at < total:
            m = min(len(raw), _u32(d, p + 4), total - at)
            out[at:at + m] = raw[:m]
        p += size
    return bytes(out)


def blocks(d):
    """A run of blocks without the file head, its size from the blocks themselves (Carbon on the Xbox 360)."""
    total, p = 0, 0
    while p + 24 <= len(d) and is_block(d, p):
        size = _u32(d, p + 8)
        if size < 24:
            break
        total = max(total, _u32(d, p + 12) + _u32(d, p + 4))
        p += size
    return block_run(d, 0, len(d), total)


def unpack(d):
    d = bytes(d)
    if is_huff(d):
        return huff(d)
    if is_jdlz(d):
        return jdlz(d)
    if is_comp(d):
        return comp(d)
    if is_raww(d):
        return d[16:]
    if is_rfpk(d):
        return refpack(d)
    if is_blocks(d):
        return block_run(d, 16, len(d), _u32(d, 4))
    return d


def unpack_at(d, o):
    return unpack(d[o:o + _u32(d, o + 12)])
