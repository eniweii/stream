"""Find chunks by id in a chunk file, looking inside the chunks that hold chunks (ids with the high bit set)."""
import struct


def find_chunks(data, wanted, start=0, end=None, depth=0, out=None):
    """[(offset of payload, size)] of every chunk with this id."""
    out = [] if out is None else out
    end = len(data) if end is None else end
    off = start
    while off + 8 <= end:
        cid, size = struct.unpack_from("<II", data, off)
        body = off + 8
        if body + size > end:
            break
        if cid == wanted:
            out.append((body, size))
        elif (cid & 0x80000000) and size >= 8 and depth < 5 and cid != 0x80134010:
            find_chunks(data, wanted, body, body + size, depth + 1, out)
        off = body + size
    return out
