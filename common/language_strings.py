"""language_strings.py - the localized strings of the game (LANGUAGES/English_Global.bin, English_Frontend.bin, English_InGame.bin ...).

A language file is a block file; its string blocks (id 0x00039000, also inside containers) hold
    i32 entry count, i32 hash table offset, i32 text offset, collection name (16 bytes), hash table (u32 key, i32 text offset), texts (zero ended UTF-8)
The key is the FEng hash of the label, as the game's GetLocalizedString(hash) and FEngSetLanguageHash look it up:
FEHashUpper(label) = start 0xFFFFFFFF, per character hash = hash * 33 + upper case character (Most Wanted decomp, FEList.cpp).
The language of a file is the part of its name before the first '_' (English_Global.bin -> English). "^" in a text is a line break.
Port of fng_str.py of apt_viewer (Darius/Nikki STRBlock); read-only.
"""
import os
import struct

STR_BLOCK = 0x00039000
MAX_BIN_SIZE = 4 * 1024 * 1024         # language files are small; bigger files are not read
MAX_HOPS = 200000


def fe_hash_upper(text):
    """The hash of a label (FEHashUpper)."""
    h = 0xFFFFFFFF
    for c in str(text).upper():
        h = (h * 33 + (ord(c) & 0xFF)) & 0xFFFFFFFF
    return h


def language_of(path):
    stem = os.path.splitext(os.path.basename(path))[0]
    return stem.split("_")[0] if "_" in stem else stem


def parse_str_block(data):
    """(collection name, {key: text}); ValueError when the block does not fit."""
    if len(data) < 0x1C:
        raise ValueError("block is too short")
    count, hash_off, text_off = struct.unpack_from("<iii", data, 0)
    if count < 0 or hash_off < 0x1C or text_off < 0x1C or hash_off + count * 8 > len(data) or text_off > len(data):
        raise ValueError("offsets are outside the block (entries %d, hashes at %d, texts at %d)" % (count, hash_off, text_off))
    name = data[12:28].split(b"\0")[0].decode("latin-1")
    texts = {}
    for i in range(count):
        key, offset = struct.unpack_from("<Ii", data, hash_off + i * 8)
        start = text_off + offset
        if offset < 0 or start >= len(data):
            raise ValueError("text of entry %d is outside the block" % i)
        end = data.find(b"\0", start)
        texts.setdefault(key, data[start:len(data) if end < 0 else end].decode("utf-8", "replace"))
    return name, texts


def _blocks(data):
    """Payloads of every string block of a block file, also inside containers."""
    found, hops = [], [0]

    def walk(pos, end):
        while pos + 8 <= end:
            hops[0] += 1
            if hops[0] > MAX_HOPS:
                return
            cid, size = struct.unpack_from("<II", data, pos)
            if pos + 8 + size > end:
                return
            if cid == STR_BLOCK:
                found.append(data[pos + 8:pos + 8 + size])
            elif cid & 0x80000000:
                walk(pos + 8, pos + 8 + size)
            pos += 8 + size
    walk(0, len(data))
    return found


def load_files(paths):
    """{language: {key: text}} of the given language files, plus a list of problems."""
    languages, problems = {}, []
    for path in paths:
        try:
            if os.path.getsize(path) > MAX_BIN_SIZE:
                continue
            with open(path, "rb") as f:
                data = f.read()
        except OSError as exc:
            problems.append("%s: %s" % (os.path.basename(path), exc))
            continue
        for block in _blocks(data):
            try:
                _name, texts = parse_str_block(block)
            except (ValueError, struct.error) as exc:
                problems.append("%s: %s" % (os.path.basename(path), exc))
                continue
            target = languages.setdefault(language_of(path), {})
            for key, text in texts.items():
                target.setdefault(key, text)
    return languages, problems


def load_folder(folder):
    """Every .bin file of a LANGUAGES folder."""
    paths = sorted(os.path.join(folder, n) for n in os.listdir(folder) if n.lower().endswith(".bin"))
    return load_files(paths)
