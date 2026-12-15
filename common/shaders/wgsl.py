"""D3D9 shader bytecode (as dx9dec's bytecode.parse gives it) to WGSL, one instruction at a time. Every register is a vec4<f32>.

    body = Translator(shader, constants).translate()      # WGSL statements; .used, .defs, .samplers, .inputs, .outputs tell the rest

Handles what Carbon's world shaders use: vs/ps 1.1 to 3.0 arithmetic, texture reads, rep / loop / if / predicates. Relative
constant addressing (bone palettes) is not handled and raises Unsupported, so that the effect falls back to the plain shader."""

(TEMP, INPUT, CONST, ADDR, RASTOUT, ATTROUT, OUTPUT, CONSTINT, COLOROUT, DEPTHOUT, SAMPLER,
 CONST2, CONST3, CONST4, CONSTBOOL, LOOP, TEMPFLOAT16, MISCTYPE, LABEL, PREDICATE) = range(20)
XYZW = "xyzw"
ZERO, ONE = "vec4<f32>(0.0)", "vec4<f32>(1.0)"


class Unsupported(Exception):
    pass


def f(x):
    """A float literal WGSL accepts."""
    x = float(x)
    if x != x:
        return "0.0"
    x = max(-3.0e38, min(3.0e38, x))
    s = "%.9g" % x
    return s if ("." in s or "e" in s) else s + ".0"


def vec(values):
    return "vec4<f32>(%s)" % ", ".join(f(v) for v in values)


class Translator(object):
    def __init__(self, shader):
        self.sh = shader
        self.ps = shader.kind == "ps"
        self.defs = {}              # constant register -> value given inside the shader
        self.ints = {}
        self.used = set()           # constant registers read from the caller
        self.temps = set()
        self.samplers = {}          # register -> texture type ("2d", "cube", ...)
        self.inputs = {}            # register key -> (usage name, index)
        self.outputs = {}           # register key -> (usage name, index)
        self.lines = []
        self.depth = 1
        self.tmp = 0

    # ------------------------------------------------------------------------------------- registers
    def _name(self, p):
        t, n = p.type, p.num
        if p.rel is not None:
            raise Unsupported("relative addressing")
        if t == TEMP:
            self.temps.add("r%d" % n)
            return "r%d" % n
        if t in (CONST, CONST2, CONST3, CONST4):
            n += {CONST: 0, CONST2: 2048, CONST3: 4096, CONST4: 6144}[t]
            if n in self.defs:
                return vec(self.defs[n])
            self.used.add(n)
            return "c%d" % n
        if t == INPUT:
            if self.ps and self.sh.version < 30:
                self.inputs.setdefault((t, n), ("color", n))
            return "v%d" % n
        if t == ADDR:                               # a0 in a vertex shader, t# in a pixel shader
            if self.ps:
                if self.sh.version < 14:
                    self.temps.add("t%d" % n)
                self.inputs.setdefault((t, n), ("texcoord", n))
                return "t%d" % n
            raise Unsupported("address register")
        if t == RASTOUT:
            self.outputs[(t, n)] = (("position", 0), ("fog", 0), ("psize", 0))[n]
            return ("oPos", "oFog", "oPts")[n]
        if t == ATTROUT:
            self.outputs[(t, n)] = ("color", n)
            return "oD%d" % n
        if t == OUTPUT:
            if self.sh.version < 30:
                self.outputs[(t, n)] = ("texcoord", n)
            return "o%d" % n
        if t == COLOROUT:
            return "oC%d" % n
        if t == DEPTHOUT:
            return "oDepth"
        if t == PREDICATE:
            return "p0"
        if t == MISCTYPE:
            return "vPos" if n == 0 else "vFace"
        raise Unsupported("register type %d" % t)

    def src(self, p):
        s = self._name(p)
        sw = "".join(XYZW[i] for i in p.swz)
        if sw != "xyzw":
            s = "%s.%s" % (s, sw)
        m = p.smod
        if m == 0:
            return s
        forms = {1: "(-%s)", 2: "(%s - vec4<f32>(0.5))", 3: "(vec4<f32>(0.5) - %s)", 4: "((%s - vec4<f32>(0.5)) * 2.0)",
                 5: "((vec4<f32>(0.5) - %s) * 2.0)", 6: "(vec4<f32>(1.0) - %s)", 7: "(%s * 2.0)", 8: "(%s * -2.0)",
                 11: "abs(%s)", 12: "(-abs(%s))"}
        if m not in forms:
            raise Unsupported("source modifier %d" % m)
        return forms[m] % s

    def emit(self, line):
        self.lines.append("    " * self.depth + line)

    def put(self, ins, expr):
        """Write a vec4 expression into the destination, with its mask, scale, saturate and predicate."""
        d = ins.dst
        name = self._name(d)
        if d.shift:
            expr = "(%s) * %s" % (expr, f(2.0 ** d.shift))
        if d.dmod & 1:
            expr = "clamp(%s, %s, %s)" % (expr, ZERO, ONE)
        self.tmp += 1
        t = "x%d" % self.tmp
        self.emit("let %s : vec4<f32> = %s;" % (t, expr))
        for i in range(4):
            if d.mask & (1 << i):
                line = "%s.%s = %s.%s;" % (name, XYZW[i], t, XYZW[i])
                if ins.pred is not None:
                    c = XYZW[ins.pred.swz[i]]
                    line = "if (%s(p0.%s > 0.5)) { %s }" % ("!" if ins.pred.smod == 13 else "", c, line)
                self.emit(line)

    # ------------------------------------------------------------------------------------- program
    def translate(self):
        for ins in self.sh.instrs:
            if ins.name == "def":
                self.defs[ins.dst.num + {CONST2: 2048, CONST3: 4096, CONST4: 6144}.get(ins.dst.type, 0)] = ins.values
            elif ins.name == "defi":
                self.ints[ins.dst.num] = ins.values
        for ins in self.sh.instrs:
            self.one(ins)
        return "\n".join(self.lines)

    def _cond(self, a, b, ctrl):
        op = {1: ">", 2: "==", 3: ">=", 4: "<", 5: "!=", 6: "<="}[ctrl & 7]
        return "%s.x %s %s.x" % (a, op, b)

    def one(self, ins):
        n = ins.name
        if n in ("def", "defi", "defb", "nop", "phase"):
            return
        if n == "dcl":
            d = ins.dst
            if d.type == SAMPLER:
                self.samplers[d.num] = {2: "2d", 3: "cube", 4: "3d"}.get(ins.tex_type, "2d")
            elif d.type == MISCTYPE:
                pass
            else:
                from_dcl = (USAGE_NAMES[ins.usage], ins.usage_index)
                if d.type == OUTPUT and not self.ps and self.sh.version >= 30:
                    self.outputs[(OUTPUT, d.num)] = from_dcl
                elif self.ps and self.sh.version < 30:
                    self.inputs[(d.type, d.num)] = ("color" if d.type == INPUT else "texcoord", d.num)
                else:
                    self.inputs[(d.type, d.num)] = from_dcl
            return
        a = []
        if n not in ("tex", "texldl", "texldd", "rep", "loop", "if", "label", "call"):
            a = [self.src(p) for p in ins.src]
        simple = {"mov": "{0}", "add": "{0} + {1}", "sub": "{0} - {1}", "mul": "{0} * {1}", "mad": "{0} * {1} + {2}",
                  "min": "min({0}, {1})", "max": "max({0}, {1})", "abs": "abs({0})", "frc": "fract({0})",
                  "slt": "select(%s, %s, {0} < {1})" % (ZERO, ONE), "sge": "select(%s, %s, {0} >= {1})" % (ZERO, ONE),
                  "sgn": "sign({0})", "lrp": "mix({2}, {1}, {0})", "cmp": "select({2}, {1}, {0} >= %s)" % ZERO,
                  "cnd": "select({2}, {1}, {0} > vec4<f32>(0.5))",
                  "dp3": "vec4<f32>(dot(({0}).xyz, ({1}).xyz))", "dp4": "vec4<f32>(dot({0}, {1}))",
                  "dp2add": "vec4<f32>(dot(({0}).xy, ({1}).xy) + ({2}).x)",
                  "rcp": "vec4<f32>(d3d_rcp(({0}).x))", "rsq": "vec4<f32>(d3d_rsq(({0}).x))",
                  "exp": "vec4<f32>(exp2(({0}).x))", "expp": "vec4<f32>(exp2(({0}).x))",
                  "log": "vec4<f32>(d3d_log(({0}).x))", "logp": "vec4<f32>(d3d_log(({0}).x))",
                  "pow": "vec4<f32>(d3d_pow(({0}).x, ({1}).x))", "nrm": "d3d_nrm({0})", "lit": "d3d_lit({0})",
                  "crs": "vec4<f32>(cross(({0}).xyz, ({1}).xyz), 0.0)", "dst": "vec4<f32>(1.0, ({0}).y * ({1}).y, ({0}).z, ({1}).w)",
                  "dsx": "dpdx({0})", "dsy": "dpdy({0})"}
        if n in simple:
            self.put(ins, simple[n].format(*a))
        elif n == "sincos":
            self.put(ins, "vec4<f32>(cos(({0}).x), sin(({0}).x), 0.0, 0.0)".format(a[0]))
        elif n in ("m4x4", "m4x3", "m3x4", "m3x3", "m3x2"):
            size, rows = {"m4x4": (4, 4), "m4x3": (4, 3), "m3x4": (3, 4), "m3x3": (3, 3), "m3x2": (3, 2)}[n]
            m = ins.src[1]
            parts = []
            for i in range(rows):
                r = type(m)(m.type, m.num + i, swz=m.swz, smod=m.smod)
                parts.append("dot(%s, %s)" % (a[0], self.src(r)) if size == 4 else "dot((%s).xyz, (%s).xyz)" % (a[0], self.src(r)))
            self.put(ins, "vec4<f32>(%s)" % ", ".join(parts + ["0.0"] * (4 - rows)))
        elif n in ("tex", "texldl", "texldd"):
            self.texture(ins)
        elif n == "texkill":
            r = self._name(ins.dst)
            self.emit("if (any(%s.xyz < vec3<f32>(0.0))) { discard; }" % r)
        elif n == "rep":
            count = self.ints.get(ins.src[0].num)
            if count is None:
                raise Unsupported("loop count set by the game")
            self.tmp += 1
            self.emit("for (var k%d = 0; k%d < %d; k%d++) {" % (self.tmp, self.tmp, count[0], self.tmp))
            self.depth += 1
        elif n in ("endrep", "endloop", "endif"):
            self.depth -= 1
            self.emit("}")
        elif n == "if" and ins.op == 41:
            x, y = [self.src(p) for p in ins.src]
            self.emit("if (%s) {" % self._cond(x, y, ins.ctrl))
            self.depth += 1
        elif n == "else":
            self.depth -= 1
            self.emit("} else {")
            self.depth += 1
        elif n == "break":
            self.emit("if (%s) { break; }" % self._cond(a[0], a[1], ins.ctrl) if len(a) == 2 else "break;")
        elif n == "setp":
            self.put(ins, "select(%s, %s, %s %s %s)" % (ZERO, ONE, a[0], {1: ">", 2: "==", 3: ">=", 4: "<", 5: "!=", 6: "<="}[ins.ctrl & 7], a[1]))
        else:
            raise Unsupported("instruction " + n)

    def texture(self, ins):
        if self.sh.version < 20:
            raise Unsupported("shader model 1 texture instructions")
        coord = self.src(ins.src[0])
        reg = ins.src[1].num
        kind = self.samplers.get(reg, "2d")
        uv = "(%s).%s" % (coord, "xy" if kind == "2d" else "xyz")
        if ins.name == "tex" and ins.ctrl == 1:                  # texldp
            uv = "(%s / (%s).w)" % (uv, coord)
        if ins.name == "texldl":
            expr = "textureSampleLevel(s%d, samp, %s, (%s).w)" % (reg, uv, coord)
        elif ins.name == "texldd":
            gx, gy = self.src(ins.src[2]), self.src(ins.src[3])
            sw = "xy" if kind == "2d" else "xyz"
            expr = "textureSampleGrad(s%d, samp, %s, (%s).%s, (%s).%s)" % (reg, uv, gx, sw, gy, sw)
        elif ins.ctrl == 2:                                      # texldb
            expr = "textureSampleBias(s%d, samp, %s, clamp((%s).w, -16.0, 15.9))" % (reg, uv, coord)
        else:
            expr = "textureSample(s%d, samp, %s)" % (reg, uv)
        sw = "".join(XYZW[i] for i in ins.src[1].swz)
        self.put(ins, expr if sw == "xyzw" else "(%s).%s" % (expr, sw))


USAGE_NAMES = ["position", "blendweight", "blendindices", "normal", "psize", "texcoord", "tangent", "binormal", "tessfactor",
               "positiont", "color", "fog", "depth", "sample"]

HELPERS = """
fn d3d_rcp(x : f32) -> f32 { if (x == 0.0) { return 3.0e38; } return 1.0 / x; }
fn d3d_rsq(x : f32) -> f32 { if (x == 0.0) { return 3.0e38; } return inverseSqrt(abs(x)); }
fn d3d_log(x : f32) -> f32 { if (x == 0.0) { return -3.0e38; } return log2(abs(x)); }
fn d3d_pow(x : f32, y : f32) -> f32 { if (y == 0.0) { return 1.0; } if (x == 0.0) { return 0.0; } return pow(abs(x), y); }
fn d3d_nrm(v : vec4<f32>) -> vec4<f32> { return v * d3d_rsq(dot(v.xyz, v.xyz)); }
fn d3d_lit(v : vec4<f32>) -> vec4<f32> {
    var z = 0.0;
    if (v.x > 0.0 && v.y > 0.0) { z = pow(v.y, clamp(v.w, -127.9961, 127.9961)); }
    return vec4<f32>(1.0, max(v.x, 0.0), z, 1.0);
}
"""
