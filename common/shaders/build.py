"""The engine's shaders, built on this machine from the game's exe with dx9dec (folder chosen in Settings).

    build(dx9dec_folder, exe, out_folder, detail=3)     # -> index dict; writes <EFFECT>.wgsl files and index.json
    python -m common.shaders.build DX9DEC_FOLDER NFSC.exe [OUT]

A material names its effect by number (NFS-ModTools: CarbonSolidReader.InternalEffectId); the exe holds one D3DX effect per name
(IDI_WORLD_FX ...), each with a technique per detail level. The technique's vertex and pixel shader are translated to WGSL.

The translated shader gets the game's constants by name. What the game sets per object (WorldViewProj, cmWorldMat ...) is worked
out from the instance's placement inside the shader, so that one draw covers every placement of a model."""
import importlib
import json
import os
import sys

from . import wgsl

VERSION = 2
# effect number (material) -> effect resource of the exe
CARBON_EFFECTS = {0: "IDI_WORLD_FX", 1: "IDI_WORLDREFLECT_FX", 3: "IDI_WORLDNORMALMAP_FX", 13: "IDI_WORLDPRELIT_FX",
                  15: "IDI_SKY_FX", 20: "IDI_WORLDNORMALMAPNOFOG_FX", 25: "IDI_GLASSREFLECTSHADER_FX"}
ALPHA_IS_NOT_OPACITY = (1, 25)          # the diffuse alpha is the reflection mask of roads and glass: never blended
ROAD_EFFECT = 1                        # IDI_WORLDREFLECT_FX: MISCMAP1 is the mirrored picture of the scene
SKY_EFFECTS = (15,)
USAGE_LOCATION = dict([(("texcoord", i), i) for i in range(8)] + [(("color", 0), 8), (("color", 1), 9), (("fog", 0), 10)])


def load_dx9dec(folder):
    """dx9dec's modules (bytecode, ctab, effect) from the folder that holds it (or the package folder itself)."""
    folder = os.path.abspath(folder or "")
    for base in (folder, os.path.dirname(folder)):
        if os.path.isfile(os.path.join(base, "dx9dec", "bytecode.py")):
            if base not in sys.path:
                sys.path.append(base)
            return [importlib.import_module("dx9dec." + m) for m in ("bytecode", "ctab", "effect")]
    raise ValueError("no dx9dec in %r (Settings: dx9dec folder)" % folder)


def _annotation(tech, name):
    for a in tech.get("annotations") or ():
        if (a.get("info") or a).get("name") == name:
            v = a.get("value")
            while isinstance(v, (list, tuple)) and v:
                v = v[0]
            return v
    return None


def pick_technique(effect, detail):
    """(technique, {'VertexShader': blob, 'PixelShader': blob}) of the wanted detail level, else the nearest; rain and low-detail
    variants only when there is nothing else."""
    found = []
    for i, t in enumerate(effect.techs):
        for p in t["passes"][:1]:
            blobs = dict((s["op"], s["blob"]) for s in p["states"] if s.get("blob") and s["op"] in ("VertexShader", "PixelShader"))
            if len(blobs) == 2:
                level = _annotation(t, "shader")
                level = int(level) if isinstance(level, (int, float)) else 0
                name = (t["name"] or "").lower()
                found.append(((("lowlod" in name) or ("rain" in name), abs(level - detail), -level, i), t, blobs, level))
    if not found:
        raise wgsl.Unsupported("no technique with a vertex and a pixel shader")
    _key, tech, blobs, level = min(found, key=lambda x: x[0])
    return tech, blobs, level


def _translate(bytecode, ctab, blob):
    sh = bytecode.parse(blob)
    if any(c[:4] == b"PRES" for c in sh.comments):
        raise wgsl.Unsupported("preshader")
    t = wgsl.Translator(sh)
    body = t.translate()
    table = ctab.parse(sh.ctab())
    consts, samplers = {}, {}
    for c in (table.constants if table else ()):
        if c.regset == 2:                                       # float constants
            consts[c.name] = (c.reg, c.count)
        elif c.regset == 3:
            samplers[c.reg] = c.name
    return t, body, consts, samplers


def _declare(t, indent="    "):
    names = sorted(t.temps) + ["p0"]
    return "".join("%svar %s = vec4<f32>(0.0);\n" % (indent, n) for n in names)


def _overrides(consts, used, pixel):
    """Statements that put the per-object matrices into their constant registers."""
    out = []

    def regs(name):
        reg, count = consts.get(name, (0, 0))
        return [(i, reg + i) for i in range(count) if reg + i in used]
    if not pixel:
        for i, r in regs("WorldViewProj"):
            out.append("{ let row = transpose(g.view_proj)[%d]; c%d = row.x * i0 + row.y * i1 + row.z * i2 + vec4<f32>(0.0, 0.0, 0.0, row.w); }" % (i, r))
        for i, r in regs("cvLocalEyePos"):
            out.append("c%d = vec4<f32>(local_eye(i0, i1, i2), 1.0);" % r)
    for i, r in regs("cmWorldMat"):
        out.append("c%d = %s;" % (r, ("i0", "i1", "i2", "vec4<f32>(0.0, 0.0, 0.0, 1.0)")[i]))
    for i, r in regs("cmWorldMatTranspose"):
        out.append("c%d = %s;" % (r, "vec4<f32>(i0.%s, i1.%s, i2.%s, 0.0)" % ((("xyzw"[i],) * 3)) if i < 3 else "vec4<f32>(0.0, 0.0, 0.0, 1.0)"))
    return out


def module(vs, ps, lod_bias_fix=True):
    """One WGSL module (vs_main, fs_opaque, fs_cutout, fs_blend) from the two translated shaders.
    vs, ps: the (translator, body, constants, samplers) of _translate."""
    vt, vbody, vconsts, _ = vs
    pt, pbody, pconsts, psamplers = ps
    out = ["""
struct Globals {
    view_proj : mat4x4<f32>,
    eye : vec4<f32>,
    fog_colour : vec4<f32>,     // rgb, a = fog on
    params : vec4<f32>,         // unused, unused, fog per metre, textured
};
@group(0) @binding(0) var<uniform> g : Globals;
"""]
    vn = max(vt.used, default=0) + 1
    pn = max(pt.used, default=0) + 1
    out.append("@group(2) @binding(0) var<uniform> vc : array<vec4<f32>, %d>;\n" % vn)
    out.append("@group(2) @binding(1) var<uniform> pc : array<vec4<f32>, %d>;\n" % pn)
    out.append("@group(1) @binding(0) var samp : sampler;\n")
    for reg in sorted(pt.samplers):
        kind = {"2d": "texture_2d<f32>", "cube": "texture_cube<f32>", "3d": "texture_3d<f32>"}[pt.samplers[reg]]
        out.append("@group(1) @binding(%d) var s%d : %s;\n" % (reg + 1, reg, kind))
    out.append(wgsl.HELPERS)
    out.append("""
fn local_eye(i0 : vec4<f32>, i1 : vec4<f32>, i2 : vec4<f32>) -> vec3<f32> {
    let a = i0.xyz; let b = i1.xyz; let c = i2.xyz;
    let d = g.eye.xyz - vec3<f32>(i0.w, i1.w, i2.w);
    let det = dot(a, cross(b, c));
    if (abs(det) < 1.0e-9) { return d; }
    return (cross(b, c) * d.x + cross(c, a) * d.y + cross(a, b) * d.z) / det;
}
struct VOut {
    @builtin(position) position : vec4<f32>,
""")
    used_locations = []
    for key, sem in sorted(vt.outputs.items(), key=lambda kv: str(kv)):
        loc = USAGE_LOCATION.get(sem)
        if loc is not None:
            used_locations.append((loc, key, sem))
    ps_wants = []
    for key, sem in sorted(pt.inputs.items(), key=lambda kv: str(kv)):
        loc = USAGE_LOCATION.get(sem)
        if loc is None:
            raise wgsl.Unsupported("pixel shader input %s%d" % sem)
        ps_wants.append((loc, key, sem))
    locations = sorted(set(x[0] for x in used_locations) | set(x[0] for x in ps_wants) | {10})
    for loc in locations:
        out.append("    @location(%d) l%d : vec4<f32>,\n" % (loc, loc))
    out.append("""    @location(11) w0 : vec4<f32>,
    @location(12) w1 : vec4<f32>,
    @location(13) w2 : vec4<f32>,
    @location(14) world : vec3<f32>,
};

@vertex
fn vs_main(@location(0) a_pos : vec3<f32>, @location(1) a_normal : vec3<f32>, @location(2) a_uv : vec2<f32>,
           @location(3) a_bgra : vec4<f32>, @location(4) a_tangent : vec4<f32>,
           @location(5) i0 : vec4<f32>, @location(6) i1 : vec4<f32>, @location(7) i2 : vec4<f32>) -> VOut {
""")
    attributes = {("position", 0): "vec4<f32>(a_pos, 1.0)", ("normal", 0): "vec4<f32>(a_normal, 1.0)",
                  ("color", 0): "a_bgra.zyxw", ("texcoord", 0): "vec4<f32>(a_uv, 0.0, 1.0)", ("tangent", 0): "a_tangent"}
    for (rtype, num), sem in sorted(vt.inputs.items(), key=lambda kv: str(kv)):
        out.append("    let v%d : vec4<f32> = %s;\n" % (num, attributes.get(sem, "vec4<f32>(0.0, 0.0, 0.0, 1.0)")))
    for r in sorted(vt.used):
        out.append("    var c%d = vc[%d];\n" % (r, r))
    for line in _overrides(vconsts, vt.used, False):
        out.append("    %s\n" % line)
    out.append(_declare(vt))
    names = {}
    for (rtype, num), sem in vt.outputs.items():
        names[(rtype, num)] = {wgsl.RASTOUT: ("oPos", "oFog", "oPts"), wgsl.ATTROUT: ("oD0", "oD1"), wgsl.OUTPUT: None}[rtype]
        names[(rtype, num)] = names[(rtype, num)][num] if names[(rtype, num)] else "o%d" % num
    if vt.sh.version < 30:
        names.setdefault((wgsl.RASTOUT, 0), "oPos")
    for name in sorted(set(names.values())):
        out.append("    var %s = %s;\n" % (name, "vec4<f32>(1.0)" if name == "oFog" else "vec4<f32>(0.0)"))
    position = next((names[k] for k, sem in vt.outputs.items() if sem == ("position", 0)), "oPos")
    out.append(vbody + "\n")
    out.append("    var o : VOut;\n    o.position = %s;\n" % position)
    for loc in locations:
        src = next((names[k] for l, k, _s in used_locations if l == loc), None)
        out.append("    o.l%d = %s;\n" % (loc, src or ("vec4<f32>(1.0)" if loc == 10 else "vec4<f32>(0.0)")))
    out.append("""    o.w0 = i0;
    o.w1 = i1;
    o.w2 = i2;
    let h = vec4<f32>(a_pos, 1.0);
    o.world = vec3<f32>(dot(h, i0), dot(h, i1), dot(h, i2));
    return o;
}

fn surface(in : VOut) -> vec4<f32> {
    let i0 = in.w0; let i1 = in.w1; let i2 = in.w2;
""")
    for loc, (rtype, num), _sem in ps_wants:
        out.append("    var %s%d = in.l%d;\n" % ("t" if rtype == wgsl.ADDR else "v", num, loc))
    for r in sorted(pt.used):
        out.append("    var c%d = pc[%d];\n" % (r, r))
    for line in _overrides(pconsts, pt.used, True):
        out.append("    %s\n" % line)
    temps = set(pt.temps) - set("t%d" % n for _l, (rt, n), _s in ps_wants if rt == wgsl.ADDR)
    out.append("".join("    var %s = vec4<f32>(0.0);\n" % n for n in sorted(temps) + ["p0"]))
    out.append("    var oC0 = vec4<f32>(0.0);\n    var oC1 = vec4<f32>(0.0);\n")
    out.append(pbody + "\n")
    if pt.sh.version < 20:
        out.append("    oC0 = r0;\n")
    out.append("""    let fade = (1.0 - exp(-distance(in.world, g.eye.xyz) * g.params.z)) * g.fog_colour.a;
    return vec4<f32>(mix(clamp(oC0.rgb, vec3<f32>(0.0), vec3<f32>(1.0)), g.fog_colour.rgb, fade), clamp(oC0.a, 0.0, 1.0));
}

@fragment
fn fs_opaque(in : VOut) -> @location(0) vec4<f32> {
    return vec4<f32>(surface(in).rgb, 1.0);
}

@fragment
fn fs_cutout(in : VOut) -> @location(0) vec4<f32> {
    let c = surface(in);
    if (c.a < 0.4) {
        discard;
    }
    return vec4<f32>(c.rgb, 1.0);
}

@fragment
fn fs_blend(in : VOut) -> @location(0) vec4<f32> {
    return surface(in);
}
""")
    return "".join(out)


def find_exe(game_root, effect_module):
    """The exe of the game folder that holds the effects."""
    exes = sorted((n for n in os.listdir(game_root) if n.lower().endswith(".exe")), key=lambda n: (n.lower() != "nfsc.exe", n.lower()))
    for n in exes:
        path = os.path.join(game_root, n)
        with open(path, "rb") as fh:
            data = fh.read()
        if any(name == "IDI_WORLD_FX" for _o, _s, name in effect_module.find_effects(data, n)):
            return path
    raise ValueError("no exe with IDI_WORLD_FX in %s" % game_root)


def up_to_date(out_folder, game_root, detail):
    """True when out_folder holds what build() would make now."""
    try:
        with open(os.path.join(out_folder, "index.json"), encoding="utf-8") as fh:
            ix = json.load(fh)
        return ix["version"] == VERSION and ix["detail"] == detail and os.path.getsize(os.path.join(game_root, ix["exe"])) == ix["exe_size"]
    except (OSError, ValueError, KeyError):
        return False


def build(dx9dec_folder, exe, out_folder, detail=3):
    """Translate the world effects of `exe`. exe may be the game folder. Returns the index (also written to out_folder/index.json);
    an effect that cannot be translated is listed under 'failed' and drawn with the built-in shader."""
    bytecode, ctab, effect = load_dx9dec(dx9dec_folder)
    if os.path.isdir(exe):
        exe = find_exe(exe, effect)
    with open(exe, "rb") as fh:
        data = fh.read()
    found = dict((name, (off, size)) for off, size, name in effect.find_effects(data, os.path.basename(exe)))
    os.makedirs(out_folder, exist_ok=True)
    index = dict(version=VERSION, exe=os.path.basename(exe), exe_size=len(data), detail=detail, effects={}, failed={})
    for number, name in sorted(CARBON_EFFECTS.items()):
        try:
            if name not in found:
                raise wgsl.Unsupported("not in the exe")
            off, size = found[name]
            fx = effect.Effect(data[off:off + size])
            tech, blobs, level = pick_technique(fx, detail)
            vs = _translate(bytecode, ctab, blobs["VertexShader"])
            ps = _translate(bytecode, ctab, blobs["PixelShader"])
            code = module(vs, ps)
            with open(os.path.join(out_folder, name + ".wgsl"), "w", encoding="utf-8") as fh:
                fh.write(code)
            defaults = {}
            for p in fx.params:
                v = p.get("value")
                flat = []

                def walk(x):
                    if isinstance(x, (int, float)):
                        flat.append(float(x))
                    elif isinstance(x, (list, tuple)):
                        for y in x:
                            walk(y)
                walk(v)
                if flat:
                    defaults[p.get("name")] = flat[:16]
            index["effects"][str(number)] = dict(
                name=name, file=name + ".wgsl", technique=tech["name"], level=level, vs=vs[2], ps=ps[2],
                vs_size=max(vs[0].used, default=0) + 1, ps_size=max(ps[0].used, default=0) + 1,
                samplers=dict((str(r), [ps[3].get(r, ""), ps[0].samplers[r]]) for r in ps[0].samplers), defaults=defaults)
        except Exception as exc:
            index["failed"][str(number)] = "%s: %s: %s" % (name, type(exc).__name__, exc)
    with open(os.path.join(out_folder, "index.json"), "w", encoding="utf-8") as fh:
        json.dump(index, fh, indent=1)
    return index


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    ix = build(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else os.path.join("outputs", "shaders", "carbon"))
    for k, e in sorted(ix["effects"].items(), key=lambda kv: int(kv[0])):
        print("effect %2s  %-30s technique %s (detail %d)" % (k, e["name"], e["technique"], e["level"]))
    for k, why in ix["failed"].items():
        print("effect %2s  NOT TRANSLATED  %s" % (k, why))
