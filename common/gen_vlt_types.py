"""Builds common/nfs_vlt_types_data.py from a checkout of NFSTools/VaultLib (dev branch).

    git clone --depth 1 -b dev https://github.com/NFSTools/VaultLib <dir>
    python gen_vlt_types.py <dir>

What it turns into data (no C# code is run or copied, only the definitions are read):
  enum   -> {"kind": "enum", "size": None|1|2|4, "values": {int: member name}}
  struct -> {"kind": "struct", "fields": [[name, primitive], ...]}      (only when every field is a primitive)
  class with MappedTo = typeof(int/uint/short/...) -> {"kind": "map", "prim": "int"}
Classes that carry their own Read code (anything else) are written to the "manual" list of the game: nfs_vlt.py
reads those by hand or keeps them as Raw bytes and shows them in the report, never silently.

Games and what each registers (VaultLib ModuleDef): Speed framework + the Support.<Game> project.
"""
import pprint
import os
import re
import sys

GAMES = {"CARBON": "Support.Carbon", "MOSTWANTED": "Support.MostWanted", "PROSTREET": "Support.ProStreet",
         "UNDERCOVER": "Support.Undercover", "WORLD": "Support.World"}
PRIMS = {"float": "float", "int": "int", "uint": "uint", "short": "short", "ushort": "ushort", "byte": "byte",
         "sbyte": "sbyte", "long": "long", "ulong": "ulong", "bool": "bool", "Int32": "int", "UInt32": "uint",
         "Int16": "short", "UInt16": "ushort", "Single": "float", "Byte": "byte"}
ENUM_SIZES = {"byte": 1, "sbyte": 1, "short": 2, "ushort": 2, "int": 4, "uint": 4}

_ATTR = re.compile(r'\[VltTypeInfo\(([^\]]*)\)\]\s*(?:\[[^\]]*\]\s*)*public\s+(?:abstract\s+|sealed\s+|partial\s+)*'
                   r'(enum|struct|class)\s+(\w+)(?:\s*:\s*(\w+))?\s*(?:<[^>]*>)?[^{;]*\{', re.S)


def _body(text, start):
    """Text of the {...} block whose '{' is at start - 1."""
    depth, i = 1, start
    while i < len(text) and depth:
        c = text[i]
        depth += (c == "{") - (c == "}")
        i += 1
    return text[start:i - 1]


def _enum_values(body):
    values, nxt, env = {}, 0, {}
    body = re.sub(r"//[^\n]*", "", body)
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    for part in body.split(","):
        part = re.sub(r"\[[^\]]*\]", "", part).strip()
        if not part:
            continue
        m = re.match(r"(\w+)\s*(?:=\s*(.+))?$", part, re.S)
        if not m:
            continue
        name, expr = m.group(1), m.group(2)
        if expr is not None:
            expr = expr.strip()
            try:
                nxt = int(eval(re.sub(r"\b([A-Za-z_]\w*)\b", lambda x: str(env[x.group(1)]) if x.group(1) in env else x.group(1), expr),
                               {"__builtins__": {}}, {}))
            except Exception:
                return None
        env[name] = nxt
        values.setdefault(nxt, name)
        nxt += 1
    return values


_KEYS = ("BinKey32", "Key32", "VltKey32")
_VECS = {"Vector2": "vec2", "Vector3": "vec3", "Vector4": "vec4"}


def _struct_fields(body, cname, nested):
    """[[field, type]] where type is a primitive, key, refspec, vec2/3/4 or 'type:<C# name>' (resolved by nfs_vlt)."""
    fields = []
    for m in re.finditer(r"public\s+(\w+)\s+([\w\s,]+);", body):
        tname = m.group(1)
        if tname in PRIMS:
            t = PRIMS[tname]
        elif tname in _KEYS:
            t = "key"
        elif tname == "RefSpec32":
            t = "refspec"
        elif tname in _VECS:
            t = _VECS[tname]
        elif tname in nested:
            t = "type:%s.%s" % (cname, tname)
        elif re.match(r"^[A-Za-z_]\w*$", tname) and tname not in ("string", "object"):
            t = "type:" + tname
        else:
            return None
        for n in m.group(2).split(","):
            fields.append([n.strip(), t])
    return fields or None


def scan(project_dir):
    out = {}
    for root, _dirs, files in os.walk(project_dir):
        for fn in files:
            if not fn.endswith(".cs"):
                continue
            text = open(os.path.join(root, fn), encoding="utf-8-sig").read()
            for m in _ATTR.finditer(text):
                arg, kind, cname, under = m.group(1), m.group(2), m.group(3), m.group(4)
                nm = re.match(r'\s*(?:"([^"]+)"|nameof\((\w+)\))', arg)
                name = nm.group(1) or nm.group(2)
                mp = re.search(r"MappedTo\s*=\s*typeof\((\w+)\)", arg)
                body = _body(text, m.end())
                nested = {}
                for em in re.finditer(r"enum\s+(\w+)\s*(?::\s*(\w+))?\s*\{", body):
                    vals = _enum_values(_body(body, em.end()))
                    if vals is not None:
                        nested[em.group(1)] = {"kind": "enum", "size": ENUM_SIZES.get(PRIMS.get(em.group(2) or "int", "int")),
                                               "values": vals, "cs": "%s.%s" % (cname, em.group(1)),
                                               "source": os.path.relpath(os.path.join(root, fn), project_dir).replace("\\", "/")}
                if mp and mp.group(1) in PRIMS:
                    spec = {"kind": "map", "prim": PRIMS[mp.group(1)]}
                elif mp:
                    spec = {"kind": "manual", "why": "mapped to " + mp.group(1)}
                elif kind == "enum":
                    vals = _enum_values(body)
                    spec = {"kind": "enum", "size": ENUM_SIZES.get(PRIMS.get(under or "int", "int")), "values": vals} \
                        if vals is not None else {"kind": "manual", "why": "enum with expressions"}
                elif kind == "struct":
                    fields = _struct_fields(body, cname, nested)
                    spec = {"kind": "struct", "fields": fields} if fields else {"kind": "manual", "why": "struct with fields of an unsupported type"}
                else:
                    spec = {"kind": "manual", "why": "class with its own Read"}
                spec["source"] = os.path.relpath(os.path.join(root, fn), project_dir).replace("\\", "/")
                spec["cs"] = cname
                out[name] = spec
                for en, espec in nested.items():
                    out["%s.%s" % (cname, en)] = espec
    # public enums without a VltTypeInfo attribute (used as struct fields, e.g. eFEPartUpgradeLevels): kept by C# name
    known = set(sp.get("cs") for sp in out.values())
    for root, _dirs, files in os.walk(project_dir):
        for fn in files:
            if not fn.endswith(".cs"):
                continue
            text = open(os.path.join(root, fn), encoding="utf-8-sig").read()
            for em in re.finditer(r"public\s+enum\s+(\w+)\s*(?::\s*(\w+))?\s*\{", text):
                if em.group(1) in known:
                    continue
                vals = _enum_values(_body(text, em.end()))
                if vals is not None:
                    out["cs:" + em.group(1)] = {"kind": "enum", "size": ENUM_SIZES.get(PRIMS.get(em.group(2) or "int", "int")),
                                                "values": vals, "cs": em.group(1),
                                                "source": os.path.relpath(os.path.join(root, fn), project_dir).replace("\\", "/")}
    return out


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    base = sys.argv[1]
    commit = ""
    head = os.path.join(base, ".git", "HEAD")
    try:
        ref = open(head).read().strip()
        if ref.startswith("ref:"):
            commit = open(os.path.join(base, ".git", ref.split()[1])).read().strip()[:7]
        else:
            commit = ref[:7]
    except OSError:
        pass
    speed = scan(os.path.join(base, "VaultLib.Frameworks.Speed"))
    games = {}
    for game, proj in GAMES.items():
        d = os.path.join(base, "VaultLib." + proj)
        games[game] = scan(d) if os.path.isdir(d) else {}
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nfs_vlt_types_data.py")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write('"""Generated by gen_vlt_types.py from NFSTools/VaultLib dev %s. Do not edit; run the generator again."""\n' % commit)
        f.write("VAULTLIB_COMMIT = %r\n" % commit)
        f.write("SPEED = " + pprint.pformat(speed, width=140, sort_dicts=True) + "\n")
        f.write("GAMES = " + pprint.pformat(games, width=140, sort_dicts=True) + "\n")
    kinds = {}
    for table in [speed] + list(games.values()):
        for spec in table.values():
            kinds[spec["kind"]] = kinds.get(spec["kind"], 0) + 1
    print("wrote %s  (%s)" % (path, ", ".join("%s %d" % kv for kv in sorted(kinds.items()))))


if __name__ == "__main__":
    main()
