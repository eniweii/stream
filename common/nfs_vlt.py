"""Read-only reader for the AttribSys (VLT) vault packs of the Black Box NFS games (attributes.bin, fe_attrib.bin,
gameplay.bin ...), ported from NFSTools/VaultLib (dev branch, Core loader + ModernBase exports, 32-bit keys).

No writing and no packing: the game files stay untouched, Attribulator keeps doing the editing.

    import nfs_vlt
    db = nfs_vlt.load_game("D:/Games/Carbon/GLOBAL", "CARBON")       # picks the files of the game profile
    db = nfs_vlt.load_files(["attributes.bin", "gameplay.bin"])      # or name the files yourself
    row = db.find("gameplay", "some_collection_name")                # class name, collection name (or 0xHASH)
    value = row.get("FieldName")                                     # follows the parent chain like the game does
    print(db.report())                                               # counts, unknown types, read errors

Layout of a pack (same as VaultLib StandardVaultPack): 'VPAK' header, one 20-byte entry per vault (name offset,
BIN size, VLT size, BIN offset, VLT offset), then per vault a BIN stream (string table chunk) and a VLT stream
(version, start, dependency, export, data and pointer chunks). Pointers are fixed up in place first, then the exports
are read: DatabaseLoadData (type names and sizes), ClassLoadData (field definitions), CollectionLoadData (rows).
Parents are linked after every file is loaded because a row can have its parent in another file.
"""
# stream bootstrap: make the shared library folders importable
import pathlib as _pl, sys as _sys
_sys.path[:0] = [str(_pl.Path(__file__).resolve().parents[1] / _d) for _d in ['common', 'region', 'scenery', 'solids_materials']]

import os
import struct

import nfs_vlt_types_data as _tdata
from collections import Counter, OrderedDict

from nfs_hashing import vlt_hash

try:
    from nfs_hash_dictionary import resolve_vlt as _resolve_vlt
except Exception:  # the word list is optional
    _resolve_vlt = None

# game profiles: which files the game has (from Attribulator.Plugins.SpeedProfiles, PC 32-bit)
# layout: "modern" (static data, 16-byte export entries) or "legacy" (Most Wanted); stringkey: Attrib::StringKey is
# 32 or 64 bit; types: the game key of nfs_vlt_types_data. PC little-endian only for now (see NFS_VLT_ROADMAP.md).
PROFILES = {
    "CARBON": dict(files=["attributes.bin", "fe_attrib.bin", "gameplay.bin"], layout="modern", stringkey=32, types="CARBON"),
    "MOSTWANTED": dict(files=["attributes.bin", "fe_attrib.bin", "gameplay.bin"], layout="legacy", stringkey=64, types="MOSTWANTED"),
    "PROSTREET": dict(files=["attributes.bin", "cars_vault.bin", "fe_attrib.bin", "gameplay.bin"], layout="modern", stringkey=32, types="PROSTREET"),
    "UNDERCOVER": dict(files=["attributes.bin", "cars_vault.bin", "fe_attrib.bin", "gameplay.bin"], layout="modern", stringkey=32, types="UNDERCOVER"),
}

ID_STRINGS = 0x53747245      # BIN string table
ID_VERSION = 0x56657273
ID_EXPORT = 0x4578704E
ID_POINTERS = 0x5074724E

FLAG_ARRAY, FLAG_IN_LAYOUT, FLAG_STATIC, FLAG_HANDLER = 0x1, 0x2, 0x10, 0x20
NODE_ARRAY, NODE_HANDLER, NODE_INLINE = 0x02, 0x08, 0x40

PTR_END, PTR_NULL, PTR_SET_TARGET, PTR_DEP_RELATIVE = 0, 1, 2, 3


def key_name(key):
    """Name of a 32-bit VLT key from the word list, else 0xHASH."""
    if key == 0:
        return ""
    if _resolve_vlt is not None:
        try:
            name = _resolve_vlt(key)
        except Exception:
            name = None
        if name:
            return name
    return "0x%08X" % key


_NO_READER = object()


class Raw(object):
    """A value of a type this reader has no reader for yet: the bytes and the type name (listed in the report)."""
    __slots__ = ("type_name", "data")

    def __init__(self, type_name, data):
        self.type_name = type_name
        self.data = bytes(data)

    def as_int(self):
        return int.from_bytes(self.data, "little")

    def __repr__(self):
        return "Raw(%s, %s)" % (self.type_name, self.data.hex())


class Array(list):
    """Items of an array field plus its capacity (the vault export writes both)."""
    capacity = 0


class StringKey(object):
    __slots__ = ("key", "value")

    def __init__(self, key, value):
        self.key, self.value = key, value

    def __repr__(self):
        return "StringKey(%r)" % (self.value,)


class RefSpec(object):
    __slots__ = ("class_key", "collection_key", "extra")

    def __init__(self, class_key, collection_key, extra):
        self.class_key, self.collection_key, self.extra = class_key, collection_key, extra

    def __repr__(self):
        return "RefSpec(%s, %s)" % (key_name(self.class_key), key_name(self.collection_key))


class Field(object):
    def __init__(self, cls_key, key, type_key, offset, size, max_count, flags, alignment):
        self.class_key, self.key, self.type_key = cls_key, key, type_key
        self.offset, self.size, self.max_count = offset, size, max_count
        self.flags, self.alignment = flags, alignment

    is_array = property(lambda s: bool(s.flags & FLAG_ARRAY))
    in_layout = property(lambda s: bool(s.flags & FLAG_IN_LAYOUT))
    is_static = property(lambda s: bool(s.flags & FLAG_STATIC))
    name = property(lambda s: key_name(s.key))


class Class(object):
    def __init__(self, key, layout_size, static_size):
        self.key, self.layout_size, self.static_size = key, layout_size, static_size
        self.fields = OrderedDict()

    name = property(lambda s: key_name(s.key))

    @property
    def base_fields(self):
        return sorted((f for f in self.fields.values() if f.in_layout), key=lambda f: f.offset)

    @property
    def static_fields(self):
        return sorted((f for f in self.fields.values() if f.is_static), key=lambda f: f.offset)


class Collection(object):
    def __init__(self, vault, cls, key, parent_key):
        self.vault, self.cls, self.key, self.parent_key = vault, cls, key, parent_key
        self.parent = None
        self.data = {}          # field key -> value (own values only)

    name = property(lambda s: key_name(s.key))

    def get(self, field, default=None):
        """Value of a field by name or key; walks up the parent chain when this row does not set it."""
        k = field if isinstance(field, int) else vlt_hash(field)
        row, hops = self, 0
        while row is not None and hops < 64:
            if k in row.data:
                return row.data[k]
            row, hops = row.parent, hops + 1
        return default

    def own(self, field):
        k = field if isinstance(field, int) else vlt_hash(field)
        return self.data.get(k)

    def items(self, inherited=True):
        """(field name, value) of the row, parents' values included unless inherited=False."""
        merged, row, hops = OrderedDict(), self, 0
        chain = []
        while row is not None and hops < 64:
            chain.append(row)
            row, hops = row.parent, hops + 1
        for row in reversed(chain if inherited else chain[:1]):
            for k, v in row.data.items():
                merged[k] = v
        for k, v in merged.items():
            yield key_name(k), v

    def __repr__(self):
        return "<%s %s>" % (self.cls.name, self.name)


class Vault(object):
    def __init__(self, name, file):
        self.name, self.file = name, file
        self.version = None
        self.classes = []
        self.collections = []


class _Reader(object):
    """Little-endian cursor over a bytearray (no per-call object creation)."""

    def __init__(self, data):
        self.d, self.p = data, 0

    def u8(self):
        v = self.d[self.p]; self.p += 1; return v

    def u16(self):
        v = struct.unpack_from("<H", self.d, self.p)[0]; self.p += 2; return v

    def u32(self):
        v = struct.unpack_from("<I", self.d, self.p)[0]; self.p += 4; return v

    def i32(self):
        v = struct.unpack_from("<i", self.d, self.p)[0]; self.p += 4; return v

    def f32(self):
        v = struct.unpack_from("<f", self.d, self.p)[0]; self.p += 4; return v

    def take(self, n):
        v = self.d[self.p:self.p + n]
        if len(v) != n:
            raise ValueError("read past the end of the stream @0x%X" % self.p)
        self.p += n
        return v

    def align(self, n):
        if n > 1 and self.p % n:
            self.p += n - self.p % n


class _VaultImage(object):
    """One vault of a pack while it is being loaded: both streams, the string table, the export list."""

    def __init__(self, vault, bin_data, vlt_data):
        self.vault = vault
        self.bin = _Reader(bytearray(bin_data))
        self.vlt = _Reader(bytearray(vlt_data))
        self.strings = {}
        self.exports = []       # (id, type_key, size, offset)
        self.pointers = []      # (is_vlt, fixup offset, destination)
        self.dbl = None


# ---- type readers (by type name; the names are the ones VaultLib registers) --------------------------------------

def _prim(fmt, size):
    def read(db, img, field, r):
        v = struct.unpack_from(fmt, r.d, r.p)[0]
        r.p += size
        return v
    return read


def _read_bool(db, img, field, r):
    return bool(r.u8())


def _read_text(db, img, field, r):
    ptr = r.u32()
    if ptr not in img.strings:
        raise ValueError("no string at 0x%X" % ptr)
    return img.strings[ptr]


def _read_key(db, img, field, r):
    return r.u32()


def _floats(n):
    def read(db, img, field, r):
        return tuple(r.f32() for _ in range(n))
    return read


def _read_colour(db, img, field, r):
    a, b, g, rr = r.take(4)
    return (rr, g, b, a)


def _read_stringkey(db, img, field, r):
    key = r.u32()
    return StringKey(key, _read_text(db, img, field, r))


def _read_stringkey64(db, img, field, r):
    key = struct.unpack_from("<q", r.d, r.p)[0]
    r.p += 8
    r.u32()
    return StringKey(key & 0xFFFFFFFFFFFFFFFF, _read_text(db, img, field, r))


def _read_refspec(db, img, field, r):
    return RefSpec(r.u32(), r.u32(), r.u32())


def _read_blob(db, img, field, r):
    length = r.i32()
    ptr = r.u32()
    if length < 0:
        raise ValueError("negative blob length")
    if ptr == 0:
        return b""
    data = img.bin.d[ptr:ptr + length]
    if len(data) != length:
        raise ValueError("blob data past the end of the BIN stream")
    return bytes(data)


READERS = {
    "EA::Reflection::Bool": _read_bool,
    "EA::Reflection::Int8": _prim("<b", 1), "EA::Reflection::UInt8": _prim("<B", 1),
    "EA::Reflection::Int16": _prim("<h", 2), "EA::Reflection::UInt16": _prim("<H", 2),
    "EA::Reflection::Int32": _prim("<i", 4), "EA::Reflection::UInt32": _prim("<I", 4),
    "EA::Reflection::Int64": _prim("<q", 8), "EA::Reflection::UInt64": _prim("<Q", 8),
    "EA::Reflection::Float": lambda db, img, field, r: r.f32(),
    "EA::Reflection::Text": _read_text,
    "DUMMY_VltKey32": _read_key, "DUMMY_BinKey32": _read_key,
    "Attrib::Types::Vector2": _floats(2), "Attrib::Types::Vector3": _floats(3),
    "Attrib::Types::Vector4": _floats(4), "Attrib::Types::Matrix": _floats(16),
    "Attrib::Types::FloatColour": _floats(4), "Attrib::Types::Colour": _read_colour,
    "Attrib::StringKey": _read_stringkey, "Attrib::RefSpec": _read_refspec, "Attrib::Blob": _read_blob,
}
_GAMEPLAY_KEY = vlt_hash("gameplay")


def _read_gcollectionkey(db, img, field, r):
    return RefSpec(_GAMEPLAY_KEY, r.u32(), 0)       # a key into the gameplay class


def _read_effect_linkage(db, img, field, r):
    return OrderedDict([("Surface", _read_refspec(db, img, field, r)), ("Effect", _read_refspec(db, img, field, r)),
                        ("MinSpeed", r.f32()), ("MaxSpeed", r.f32())])


# C# classes with their own Read code that are ported by hand (the rest of the "manual" list is kept as Raw and
# shows up in the report).
HAND = {"GCollectionKey": _read_gcollectionkey, "EffectLinkageRecord": _read_effect_linkage}

_PRIM_FMT = {"float": ("<f", 4), "int": ("<i", 4), "uint": ("<I", 4), "short": ("<h", 2), "ushort": ("<H", 2),
             "byte": ("<B", 1), "sbyte": ("<b", 1), "long": ("<q", 8), "ulong": ("<Q", 8), "bool": ("<?", 1)}
_PRIM_SIZE = {k: v[1] for k, v in _PRIM_FMT.items()}
_PRIM_SIZE.update({"key": 4, "refspec": 12, "vec2": 8, "vec3": 12, "vec4": 16})
_PRIM_ALIGN = dict((k, v) for k, v in _PRIM_SIZE.items())
_PRIM_ALIGN.update({"refspec": 4, "vec2": 4, "vec3": 4, "vec4": 4, "long": 8, "ulong": 8})


class Database(object):
    def __init__(self, profile="CARBON"):
        if profile not in PROFILES:
            raise KeyError("unknown profile %r (have %s)" % (profile, ", ".join(sorted(PROFILES))))
        self.profile = profile
        cfg = PROFILES[profile]
        self.layout = cfg["layout"]
        self.readers = dict((vlt_hash(n), (n, fn)) for n, fn in READERS.items())
        if cfg["stringkey"] == 64:
            self.readers[vlt_hash("Attrib::StringKey")] = ("Attrib::StringKey", _read_stringkey64)
        self.specs = dict(_tdata.SPEED)
        self.specs.update(_tdata.GAMES.get(cfg["types"], {}))
        self.specs_by_cs = dict((sp["cs"], sp) for sp in self.specs.values() if "cs" in sp)
        self.enum_misses = Counter()
        self.enum_miss_values = {}
        self.files = []
        self.vaults = []
        self.types = []                 # (name, size) in DatabaseLoadData order
        self.type_names = {}            # type key -> name
        self.classes = OrderedDict()    # class key -> Class
        self.rows = []                  # every Collection
        self.by_class = {}              # class key -> {collection key: Collection}
        self.errors = []                # (vault, what, message)
        self.unknown_types = Counter()  # type name -> number of values read raw
        self.static_gaps = Counter()    # class name -> static bytes skipped
        self.dup_keys = 0

    # -- lookup ---------------------------------------------------------------------------------------------
    def find_class(self, name_or_key):
        k = name_or_key if isinstance(name_or_key, int) else vlt_hash(name_or_key)
        return self.classes.get(k)

    def find(self, class_name, collection_name):
        ck = class_name if isinstance(class_name, int) else vlt_hash(class_name)
        rk = collection_name if isinstance(collection_name, int) else vlt_hash(collection_name)
        return self.by_class.get(ck, {}).get(rk)

    def collections(self, class_name):
        ck = class_name if isinstance(class_name, int) else vlt_hash(class_name)
        return list(self.by_class.get(ck, {}).values())

    # -- field value reading --------------------------------------------------------------------------------
    def _read_value(self, img, field, r):
        """One value of a field's type at the cursor (arrays included)."""
        if field.is_array:
            return self._read_array(img, field, r)
        return self._read_item(img, field, r)

    def _read_item(self, img, field, r):
        hit = self.readers.get(field.type_key)
        start = r.p
        if hit is not None:
            value = hit[1](self, img, field, r)
            read = r.p - start
            if read != field.size:
                raise ValueError("type %s read %d bytes, field %s is %d" % (hit[0], read, field.name, field.size))
            return value
        name = self.type_names.get(field.type_key, "0x%08X" % field.type_key)
        spec = self.specs.get(name)
        if spec is not None:
            value = self._read_spec(img, name, spec, field.size, r)
            if value is not _NO_READER:
                read = r.p - start
                if read != field.size:
                    raise ValueError("type %s read %d bytes, field %s is %d" % (name, read, field.name, field.size))
                return value
        self.unknown_types[name] += 1
        return Raw(name, r.take(field.size))

    def _read_prim(self, prim, r):
        if prim == "float":
            return r.f32()
        if prim in _PRIM_FMT:
            fmt, size = _PRIM_FMT[prim]
            v = struct.unpack_from(fmt, r.d, r.p)[0]
            r.p += size
            return v
        if prim == "key":
            return r.u32()
        if prim == "refspec":
            return RefSpec(r.u32(), r.u32(), r.u32())
        n = {"vec2": 2, "vec3": 3, "vec4": 4}[prim]
        return tuple(r.f32() for _ in range(n))

    def _read_spec(self, img, name, spec, size, r):
        """Value of a type described by the generated tables (enum / struct / mapped primitive); _NO_READER when manual."""
        kind = spec["kind"]
        if kind == "map":
            if _PRIM_SIZE[spec["prim"]] != size:
                raise ValueError("type %s maps to %s but the field is %d bytes" % (name, spec["prim"], size))
            return self._read_prim(spec["prim"], r)
        if kind == "enum":
            if size not in (1, 2, 4, 8):
                raise ValueError("enum %s with field size %d" % (name, size))
            v = int.from_bytes(r.take(size), "little")
            label = spec["values"].get(v)
            if label is None and size == 4 and v >= 0x80000000:
                v -= 0x100000000                                  # enums are signed ints in C# (-1 = none)
                label = spec["values"].get(v)
            if label is None and v > 0:
                bits = [spec["values"].get(b) for b in (1 << i for i in range(32)) if v & b]
                if all(bits) and sum(1 << i for i in range(32) if v & (1 << i) and spec["values"].get(1 << i)) == v:
                    label = "|".join(bits)                        # [Flags] combination
            if label is None:
                self.enum_misses[name] += 1
                self.enum_miss_values.setdefault(name, Counter())[v] += 1
                return v
            return label
        if kind == "struct":
            out, start = OrderedDict(), r.p
            for fname, ftype in spec["fields"]:
                if ftype.startswith("type:"):
                    sub = self.specs_by_cs.get(ftype[5:])
                    if sub is None:
                        raise ValueError("struct %s: field %s has unknown type %s" % (name, fname, ftype[5:]))
                    subsize = self._spec_size(sub)
                    r.p += (-(r.p - start)) % self._spec_align(sub)       # C# sequential layout: natural alignment
                    sv = self._read_spec(img, ftype[5:], sub, subsize, r)
                    if sv is _NO_READER:
                        raise ValueError("struct %s: field %s is of a type read by hand (%s)" % (name, fname, ftype[5:]))
                    out[fname] = sv
                else:
                    r.p += (-(r.p - start)) % _PRIM_ALIGN[ftype]
                    out[fname] = self._read_prim(ftype, r)
            used = r.p - start
            if used < size and size - used < self._spec_align(spec):    # trailing padding of the struct
                r.p += size - used
            if r.p - start != size:
                raise ValueError("struct %s read %d bytes, field is %d" % (name, r.p - start, size))
            return out
        hand = HAND.get(spec.get("cs", name))
        if hand is not None:
            return hand(self, img, None, r)
        return _NO_READER

    def _spec_size(self, spec):
        kind = spec["kind"]
        if kind == "enum":
            return spec.get("size") or 4
        if kind == "map":
            return _PRIM_SIZE[spec["prim"]]
        total = 0
        for _fname, ftype in spec["fields"]:
            if ftype.startswith("type:"):
                sub = self.specs_by_cs[ftype[5:]]
                total += (-total) % self._spec_align(sub)
                total += self._spec_size(sub)
            else:
                total += (-total) % _PRIM_ALIGN[ftype]
                total += _PRIM_SIZE[ftype]
        al = self._spec_align(spec)
        return total + (-total) % al

    def _spec_align(self, spec):
        kind = spec["kind"]
        if kind == "enum":
            return spec.get("size") or 4
        if kind == "map":
            return _PRIM_SIZE[spec["prim"]]
        best = 1
        for _fname, ftype in spec["fields"]:
            a = self._spec_align(self.specs_by_cs[ftype[5:]]) if ftype.startswith("type:") else _PRIM_ALIGN[ftype]
            best = max(best, a)
        return best

    def _read_array(self, img, field, r):
        capacity = r.u16()
        count = r.u16()
        item_size = r.u16()
        encoded = r.u16()
        if count > capacity:
            raise ValueError("array length %d exceeds capacity %d" % (count, capacity))
        if item_size != field.size:
            raise ValueError("array item size %d, field %s is %d" % (item_size, field.name, field.size))
        r.p += (encoded >> 12) & 8
        items = []
        for _ in range(count):
            if r.p % field.alignment:
                raise ValueError("array item not %d-aligned @0x%X" % (field.alignment, r.p))
            items.append(self._read_item(img, field, r))
        r.p += (capacity - count) * item_size
        arr = Array(items)
        arr.capacity = capacity
        return arr

    # -- loading --------------------------------------------------------------------------------------------
    def _load_pack(self, path):
        data = open(path, "rb").read()
        fname = os.path.basename(path)
        if data[:4] != b"VPAK":
            raise ValueError("%s: not a vault pack (no VPAK header)" % fname)
        n, str_off, _str_size = struct.unpack_from("<III", data, 4)
        images = []
        for i in range(n):
            name_off, bin_size, vlt_size, bin_off, vlt_off = struct.unpack_from("<5I", data, 16 + 20 * i)
            end = data.index(b"\0", str_off + name_off)
            name = data[str_off + name_off:end].decode("latin-1")
            vault = Vault(name, fname)
            img = _VaultImage(vault, data[bin_off:bin_off + bin_size], data[vlt_off:vlt_off + vlt_size])
            self._parse_chunks(img)
            images.append(img)
            self.vaults.append(vault)
        return images

    def _parse_chunks(self, img):
        b = img.bin
        cid, size = struct.unpack_from("<II", b.d, 0)
        if cid != ID_STRINGS:
            raise ValueError("vault %s: BIN stream does not start with the string table" % img.vault.name)
        pos = 8
        while pos < size:
            end = b.d.index(b"\0", pos)
            img.strings[pos] = bytes(b.d[pos:end]).decode("latin-1")
            pos = end + 1
        v = img.vlt
        pos = 0
        while pos + 8 <= len(v.d):
            cid, size = struct.unpack_from("<II", v.d, pos)
            body = pos + 8
            if size < 8 or pos + size > len(v.d):
                raise ValueError("vault %s: overflowing chunk @0x%X" % (img.vault.name, pos))
            if cid == ID_VERSION:
                img.vault.version = struct.unpack_from("<Q", v.d, body)[0]
            elif cid == ID_EXPORT:
                (count,) = struct.unpack_from("<I", v.d, body)
                # modern entries are (id, type, size, offset); legacy ones have a zero word before the size
                esize = 20 if count and struct.unpack_from("<I", v.d, body + 4 + 8)[0] == 0 else 16
                if 4 + count * esize > size - 8:
                    raise ValueError("vault %s: export table does not fit its chunk" % img.vault.name)
                for i in range(count):
                    e = body + 4 + i * esize
                    if esize == 16:
                        eid, etype, esz, eoff = struct.unpack_from("<4I", v.d, e)
                    else:
                        eid, etype, _z, esz, eoff = struct.unpack_from("<5I", v.d, e)
                    img.exports.append((eid, etype, esz, eoff))
            elif cid == ID_POINTERS:
                is_vlt, p = False, body
                while p + 12 <= pos + size:
                    fix, ptype, index, dest = struct.unpack_from("<IHHI", v.d, p)
                    p += 12
                    if ptype == PTR_SET_TARGET:
                        is_vlt = (index == 0)
                    elif ptype in (PTR_NULL, PTR_DEP_RELATIVE):
                        img.pointers.append((is_vlt, fix, dest))
                    elif ptype == PTR_END:
                        break
            pos += size
        for is_vlt, fix, dest in img.pointers:
            struct.pack_into("<I", (v if is_vlt else b).d, fix, dest)

    def _read_database_load(self, img, off):
        r = img.vlt
        r.p = off
        r.u32(); r.u32()
        num = r.u32()
        names_ptr = r.u32()
        sizes = [r.u32() for _ in range(num)]
        b = img.bin
        pos, names = names_ptr, []
        for _ in range(num):
            end = b.d.index(b"\0", pos)
            names.append(bytes(b.d[pos:end]).decode("latin-1"))
            pos = end + 1
        self.types = list(zip(names, sizes))
        self.type_names = {vlt_hash(n): n for n in names}

    def _read_class_load(self, img, off):
        r = img.vlt
        r.p = off
        key = r.u32(); r.u32()
        num = r.i32()
        defs = r.u32()
        if self.layout == "legacy":
            layout = r.u32()
            r.u32()
            static_size = static_ptr = 0
            r.u16(); r.u16()
        else:
            static_size = r.u32()
            static_ptr = r.u32()
            layout = r.u32()
            r.u16(); r.u16()
        if defs == 0:
            raise ValueError("class definitions pointer is NULL")
        cls = Class(key, layout, static_size)
        b = img.bin
        b.p = defs
        for _ in range(num):
            fkey = b.u32(); ftype = b.u32()
            foff = b.u16(); fsize = b.u16(); fmax = b.u16()
            flags = b.u8(); align = 1 << b.u8()
            cls.fields[fkey] = Field(key, fkey, ftype, foff, fsize, fmax, flags, align)
        if static_ptr and static_size:
            self.static_gaps[cls.name] += static_size      # static field values are not read yet (gap list)
        self.classes[key] = cls
        self.by_class.setdefault(key, {})
        img.vault.classes.append(cls)

    def _read_collection_load(self, img, off):
        r = img.vlt
        r.p = off
        key, ckey, pkey = r.u32(), r.u32(), r.u32()
        reserve = r.u32(); r.u32()
        num_entries = r.u32()
        if self.layout == "legacy":
            num_types = types_len = r.u32()
        else:
            num_types = r.u16(); types_len = r.u16()
        layout_ptr = r.u32()
        cls = self.classes.get(ckey)
        if cls is None:
            raise ValueError("class 0x%08X is not defined" % ckey)
        r.p += 4 * types_len
        coll = Collection(img.vault, cls, key, pkey)
        entries = []
        for _ in range(num_entries):
            ekey = r.u32()
            data_pos = r.p
            r.u32()
            r.u16()                         # type index
            node = r.u8()
            r.u8()                          # entry flags
            entries.append((ekey, data_pos, node))
        b = img.bin
        if layout_ptr:
            base = cls.base_fields
            b.p = layout_ptr
            for f in base:
                b.align(f.alignment)
                if b.p - layout_ptr != f.offset:
                    raise ValueError("field %s of %s at 0x%X, expected offset 0x%X" % (f.name, cls.name, b.p - layout_ptr, f.offset))
                coll.data[f.key] = self._read_value(img, f, b)
        for ekey, data_pos, node in entries:
            f = cls.fields.get(ekey)
            if f is None:
                continue                    # the game ignores entries of unknown fields as well
            if f.is_static:
                raise ValueError("static field %s as an entry" % f.name)
            inline = (f.size <= 4 and not f.is_array) if self.layout == "legacy" else bool(node & NODE_INLINE)
            if inline:
                r.p = data_pos
                coll.data[ekey] = self._read_value(img, f, r)
            else:
                ptr = struct.unpack_from("<I", r.d, data_pos)[0]
                if ptr == 0 or ptr % f.alignment:
                    raise ValueError("bad attribute pointer 0x%X for field %s" % (ptr, f.name))
                b.p = ptr
                start = b.p
                coll.data[ekey] = self._read_value(img, f, b)
                if not f.is_array and b.p - start != f.size:
                    raise ValueError("field %s read %d bytes, expected %d" % (f.name, b.p - start, f.size))
        row_map = self.by_class.setdefault(ckey, {})
        if key in row_map:
            self.dup_keys += 1
        row_map[key] = coll
        self.rows.append(coll)
        img.vault.collections.append(coll)

    def load_files(self, paths):
        images = []
        for path in paths:
            self.files.append(os.path.basename(path))
            images.extend(self._load_pack(path))
        export_kinds = {vlt_hash("Attrib::DatabaseLoadData"): "db", vlt_hash("Attrib::ClassLoadData"): "class",
                        vlt_hash("Attrib::CollectionLoadData"): "coll"}
        for pass_kinds in (("db", "class"), ("coll",)):      # schema of every file first, then the rows
            for img in images:
                for eid, etype, esz, eoff in img.exports:
                    kind = export_kinds.get(etype)
                    if kind not in pass_kinds:
                        if kind is None and pass_kinds[0] == "db":
                            self.errors.append((img.vault.name, "export", "unknown export type 0x%08X" % etype))
                        continue
                    try:
                        if kind == "db":
                            self._read_database_load(img, eoff)
                        elif kind == "class":
                            self._read_class_load(img, eoff)
                        else:
                            self._read_collection_load(img, eoff)
                    except Exception as exc:
                        self.errors.append((img.vault.name, "%s export 0x%08X" % (kind, eid), str(exc)))
        self._link_parents()
        return self

    def _link_parents(self):
        for coll in self.rows:
            if coll.parent_key:
                coll.parent = self.by_class.get(coll.cls.key, {}).get(coll.parent_key)
                if coll.parent is None:
                    self.errors.append((coll.vault.name, "parent", "%s: parent 0x%08X not found" % (coll.name, coll.parent_key)))

    # -- vault-export shaped records (what the yml of Attribulator gives the tools today) ------------------------
    def records(self, class_name="gameplay"):
        """[(vault name, record)] with record = {"Name", "ParentName", "Data": {field name: value}} like the vault
        export's gameplay.yml: vectors as {"X","Y","Z"}, arrays as {"Capacity", "Data"}, references as
        {"CollectionKey": name}, enums by name. Own values only; the parent chain is the reader's job (Vault.resolve)."""
        ck = class_name if isinstance(class_name, int) else vlt_hash(class_name)
        out = []
        for vault in sorted(self.vaults, key=lambda v: v.name):
            for coll in vault.collections:
                if coll.cls.key != ck:
                    continue
                data = OrderedDict((key_name(k), _plain(v)) for k, v in coll.data.items())
                out.append((vault.name, {"Name": coll.name, "ParentName": key_name(coll.parent_key) if coll.parent_key else None,
                                         "Data": data}))
        return out

    # -- diagnostics ----------------------------------------------------------------------------------------
    def report(self, max_lines=40):
        out = []
        out.append("files: %s" % ", ".join(self.files))
        out.append("vaults %d, classes %d, collections %d (duplicate keys %d)" % (len(self.vaults), len(self.classes), len(self.rows), self.dup_keys))
        named = sum(1 for c in self.rows if not c.name.startswith("0x"))
        out.append("collection names resolved: %d of %d" % (named, len(self.rows)))
        out.append("unknown types (values kept as Raw): %d types" % len(self.unknown_types))
        for name, n in self.unknown_types.most_common(max_lines):
            out.append("  %-48s %d" % (name, n))
        out.append("enum values not in the table: %d types %s" % (len(self.enum_misses), dict(self.enum_misses.most_common(8))))
        out.append("classes with static data not read: %d" % len(self.static_gaps))
        out.append("read errors: %d" % len(self.errors))
        for e in self.errors[:max_lines]:
            out.append("  %s | %s | %s" % e)
        return "\n".join(out)


def _plain(v):
    """A value as plain Python in the shape of the vault export."""
    if isinstance(v, Array):
        return OrderedDict([("Capacity", v.capacity), ("Data", [_plain(x) for x in v])])
    if isinstance(v, tuple):
        return OrderedDict(zip("XYZW", [_plain(x) for x in v])) if len(v) <= 4 else [_plain(x) for x in v]
    if isinstance(v, RefSpec):
        return OrderedDict([("ClassKey", key_name(v.class_key)), ("CollectionKey", key_name(v.collection_key))]) \
            if v.class_key != _GAMEPLAY_KEY else OrderedDict([("CollectionKey", key_name(v.collection_key))])
    if isinstance(v, float):
        return int(v) if v == v and abs(v) < 1e15 and v == int(v) else v     # the export writes 225.0 as 225
    if isinstance(v, StringKey):
        return v.value
    if isinstance(v, OrderedDict):
        return OrderedDict((k, _plain(x)) for k, x in v.items())
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).hex()
    if isinstance(v, Raw):
        return OrderedDict([("Raw", v.data.hex()), ("Type", v.type_name)])
    return v


def load_files(paths, profile="CARBON"):
    return Database(profile).load_files([str(p) for p in paths])


def load_game(folder, profile="CARBON"):
    """Loads the files of a game profile from a folder (the GLOBAL folder of the game; case-insensitive names)."""
    if profile not in PROFILES:
        raise KeyError("unknown profile %r (have %s)" % (profile, ", ".join(sorted(PROFILES))))
    have = {n.lower(): n for n in os.listdir(folder)}
    paths = []
    for name in PROFILES[profile]["files"]:
        real = have.get(name.lower())
        if real is None:
            raise FileNotFoundError("%s not found in %s" % (name, folder))
        paths.append(os.path.join(folder, real))
    return load_files(paths, profile)


if __name__ == "__main__":
    if len(_sys.argv) < 2:
        print("usage: nfs_vlt.py <GLOBAL folder> [profile]   or   nfs_vlt.py <file.bin> [<file.bin> ...]")
        raise SystemExit(2)
    if os.path.isdir(_sys.argv[1]):
        _db = load_game(_sys.argv[1], _sys.argv[2] if len(_sys.argv) > 2 else "CARBON")
    else:
        _db = load_files(_sys.argv[1:])
    print(_db.report())
