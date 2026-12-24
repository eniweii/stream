"""The effect layer of the streamed world on the GPU: gathers flares, particles and light-pack lights around the camera every frame
and draws them as camera-facing quads after the scenery (depth tested, no depth write)."""
import math
import time

import numpy as np

from ..tracks.effects import FLARE_UNIDIRECTIONAL
from . import world_data, world_effects as fx, world_geometry, world_overlay

SHADER = """
struct View { view_proj : mat4x4<f32>, right : vec4<f32>, up : vec4<f32> };
@group(0) @binding(0) var<uniform> v : View;
@group(1) @binding(0) var tex : texture_2d<f32>;
@group(1) @binding(1) var samp : sampler;
struct VOut { @builtin(position) pos : vec4<f32>, @location(0) uv : vec2<f32>, @location(1) colour : vec4<f32> };

@vertex
fn vs(@builtin(vertex_index) i : u32, @location(0) centre : vec3<f32>, @location(1) half : f32, @location(2) colour : vec4<f32>,
      @location(3) uv : vec4<f32>, @location(4) angle : f32) -> VOut {
    var corners = array<vec2<f32>, 6>(vec2<f32>(-1.0, -1.0), vec2<f32>(1.0, -1.0), vec2<f32>(1.0, 1.0),
                                      vec2<f32>(-1.0, -1.0), vec2<f32>(1.0, 1.0), vec2<f32>(-1.0, 1.0));
    let c = corners[i];
    let r = vec2<f32>(c.x * cos(angle) - c.y * sin(angle), c.x * sin(angle) + c.y * cos(angle));
    let world = centre + (v.right.xyz * r.x + v.up.xyz * r.y) * half;
    var o : VOut;
    o.pos = v.view_proj * vec4<f32>(world, 1.0);
    o.uv = uv.xy + uv.zw * vec2<f32>(c.x * 0.5 + 0.5, 0.5 - c.y * 0.5);
    o.colour = colour;
    return o;
}

@fragment
fn fs(i : VOut) -> @location(0) vec4<f32> {
    return textureSample(tex, samp, i.uv) * i.colour;
}
"""
DOT, RING = -1, -2          # textures made here


PARTICLE_AMBIENT = 0.8          # ambient_colour of IDI_PARTICLES_FX (its default)
MARKER_LIGHT = 2.0              # marker sprites, whole sprite (1.6 in all): fitted to game screenshots, not read from the game


def particle_fx(colour, gain=1.0):
    """The colour maths of IDI_PARTICLES_FX (fuzzz / no_fuzzz), which the game draws emitter particles with: the vertex shader doubles the
    vertex colour and alpha (saturated), the pixel shader multiplies the texture by it and by the light: ambient, plus the scene lights and a
    highlight from the normal map, both left out (their values only exist while the game runs). Constant over a sprite, so done here."""
    out = np.clip(np.asarray(colour, float) * 2.0, 0.0, 1.0)
    out[:, :3] *= PARTICLE_AMBIENT * gain                   # may pass 1: it clips per texel on screen, so a white outline clips and a grey fill keeps its hue
    return out


_SPHERE = []


def _sphere_template(segments=24, stacks=8):
    """Unit sphere shared by every light: (wire lines (n, 2, 3), the same with three great circles only, triangles (m, 3, 3))."""
    if _SPHERE:
        return _SPHERE
    ang = np.linspace(0.0, 2.0 * np.pi, segments + 1)
    ring = lambda lat: np.stack([np.cos(lat) * np.cos(ang), np.cos(lat) * np.sin(ang), np.full_like(ang, np.sin(lat))], 1)
    great = [ring(0.0), np.stack([np.cos(ang), np.zeros_like(ang), np.sin(ang)], 1), np.stack([np.zeros_like(ang), np.cos(ang), np.sin(ang)], 1)]
    pairs = lambda curves: np.array([[c[i], c[i + 1]] for c in curves for i in range(segments)])
    wire = pairs(great + [ring(np.radians(a)) for a in (-60, -30, 30, 60)])
    tris = []
    for i in range(stacks):
        a0, a1 = np.pi * (i / stacks - 0.5), np.pi * ((i + 1) / stacks - 0.5)
        r0, r1 = ring(a0), ring(a1)
        for k in range(len(r0) - 1):
            tris += [[r0[k], r0[k + 1], r1[k]], [r0[k + 1], r1[k + 1], r1[k]]]
    _SPHERE.extend([wire, pairs(great), np.array(tris)])
    return _SPHERE


class Sprites(object):
    def __init__(self, world):
        w = self.wgpu = world.wgpu
        self.world, d = world, world.device
        module = d.create_shader_module(code=SHADER)
        self.view_buf = d.create_buffer(size=96, usage=w.BufferUsage.UNIFORM | w.BufferUsage.COPY_DST)
        layout = d.create_bind_group_layout(entries=[dict(binding=0, visibility=w.ShaderStage.VERTEX, buffer=dict(type="uniform"))])
        self.view_group = d.create_bind_group(layout=layout, entries=[dict(binding=0, resource=dict(buffer=self.view_buf, offset=0, size=96))])
        pl = d.create_pipeline_layout(bind_group_layouts=[layout, world.r.t_layout])
        attrs = [dict(format=f, offset=o, shader_location=i) for i, (f, o) in enumerate(
            (("float32x3", 0), ("float32", 12), ("float32x4", 16), ("float32x4", 32), ("float32", 48)))]
        self.pipelines = {}
        for add in (False, True):
            dst = "one" if add else "one-minus-src-alpha"
            blend = dict(color=dict(src_factor="src-alpha", dst_factor=dst, operation="add"),
                         alpha=dict(src_factor="one", dst_factor="one-minus-src-alpha", operation="add"))
            self.pipelines[add] = d.create_render_pipeline(
                layout=pl, vertex=dict(module=module, entry_point="vs", buffers=[dict(array_stride=64, step_mode="instance", attributes=attrs)]),
                primitive=dict(topology="triangle-list", cull_mode="none"),
                depth_stencil=dict(format="depth32float", depth_write_enabled=False, depth_compare="less-equal"),
                multisample=dict(count=1), fragment=dict(module=module, entry_point="fs", targets=[dict(format="rgba8unorm", blend=blend)]))
        self.textures = {}          # hash -> dict like WorldGpu._texture, for textures that only GLOBAL holds (None: not found)
        self.globals = {}           # hash -> tpk Texture
        self.defs = fx.Definitions(None)
        self.game_root = None       # set by the session: where the emitted solids (rings) are read from
        self._solids, self._geometry_shown = None, False
        self._geo = dict(layers=set(), drawn=0, missing=set(), odd=None, materials=set())
        self._emitted = []          # [(vertices, indices, parts)] of this frame, drawn by WorldGpu.draw_emitted
        self.geometry_note = ""             # what the emitted geometry did (for the status line): layers, particles drawn, solids that were not found
        self.extra_sets = {}        # name -> placements, self.extra is all of them
        self.extra = []             # [(group hash, position, rotation rows)] sent by the viewer (event markers), drawn with or without Emitters
        self.buffer = None
        self.buffer_size = 0
        self.counts = dict(flares=0, particles=0, lights=0)
        self.missing_textures = set()
        self.started = time.time()

    # ------------------------------------------------------------------------------------- textures
    def _made(self, kind):
        n = 64
        y, x = np.mgrid[0:n, 0:n]
        r = np.hypot(x - n / 2 + 0.5, y - n / 2 + 0.5) / (n / 2)
        a = np.clip(1.0 - r, 0, 1) ** 1.5 if kind == DOT else np.clip(1.0 - np.abs(r - 0.96) / 0.035, 0, 1)
        img = np.full((n, n, 4), 255, np.uint8)
        img[..., 3] = (a * 255).astype(np.uint8)
        return self.world._texture(dict(format="rgba8unorm", block=0, w=n, h=n, levels=[(img.tobytes(), n, n)], usage=2, blend=1))

    def texture(self, key):
        """dict(group, blend) of a texture hash: a loaded section's, GLOBAL's, else a soft dot."""
        if key in self.world.textures:
            return self.world.textures[key]
        if key not in self.textures:
            made = None
            if key in (DOT, RING):
                made = self._made(key)
            elif key in self.globals:
                d = world_data._texture(self.globals[key])
                made = self.world._texture(d) if d is not None else None
            if made is None:
                self.missing_textures.add(key)
            self.textures[key] = made
        return self.textures[key] or self.texture(DOT)

    # ------------------------------------------------------------------------------------- gathering
    @staticmethod
    def place(section, markers, lod_slot=2):
        """World positions of the flare markers of a section's instances: (positions, types, tints, outward directions).
        The game takes the markers of LOD c."""
        pos, types, tints, dirs = [], [], [], []
        if len(section.info_index):
            keys = section.info_keys[:, lod_slot][section.info_index]
            shown = world_data.hidden_bits(section) == 0
            for i in np.nonzero(shown)[0]:
                rows = markers.get(int(keys[i]))
                if not rows:
                    continue
                t = section.transforms[i].reshape(3, 4)         # columns of (R, position)
                for local, type_, tint in rows:
                    p = t[:, :3] @ np.array(local, np.float32) + t[:, 3]
                    d = p[:2] - t[:2, 3]
                    pos.append(p)
                    types.append(type_)
                    tints.append(tint)
                    dirs.append((d[0], d[1], 0.0) / (np.hypot(*d) or 1.0))
        return (np.array(pos, float).reshape(-1, 3), np.array(types, int), tints, np.array(dirs, float).reshape(-1, 3))

    def _flares(self, out, sections, eye, forward, t):
        for s in sections:
            pos, types, tints, dirs = s.flares
            if not len(pos):
                continue
            to_cam = eye - pos
            dist = np.linalg.norm(to_cam, axis=1)
            near = dist <= fx.FLARE_FAR
            for type_ in np.unique(types[near]):
                if type_ in fx.RACE_ONLY or (type_ in fx.BLINK and int(t / fx.BLINK[type_]) % 2):
                    continue
                pick = np.nonzero(near & (types == type_))[0]
                d, tc = dist[pick], to_cam[pick] / np.maximum(dist[pick], 1e-6)[:, None]
                fade = np.clip(1.0 - (d * d - fx.FLARE_NEAR ** 2) / (fx.FLARE_FAR ** 2 - fx.FLARE_NEAR ** 2), 0.0, 1.0)
                depth = np.maximum((pos[pick] - eye) @ forward, 0.0)
                for layer in self.defs.flare(int(type_)):
                    intensity = np.ones(len(pick))
                    if type_ in FLARE_UNIDIRECTIONAL:
                        intensity = np.minimum(np.maximum((dirs[pick] * tc).sum(axis=1), 0.0) ** layer["power"], 1.0)
                    size = layer["min_size"] + (layer["max_size"] - layer["min_size"]) * intensity
                    size = size * np.clip(depth / 360.0, layer["min_scale"], layer["max_scale"])
                    colour = np.tile(layer["colour"], (len(pick), 1)) * intensity[:, None]
                    colour[:, 3] *= fade
                    for j, i in enumerate(pick):                # a marker's own tint (B, G, R) replaces the vault colour
                        if tints[i] != b"\0\0\0\0":
                            colour[j, :3] = (tints[i][2] / 255.0, tints[i][1] / 255.0, tints[i][0] / 255.0)
                    keep = (size > 0) & (colour[:, 3] > 0)
                    if keep.any():
                        n = int(keep.sum())
                        self.counts["flares"] += n
                        out.append((layer["texture"], True, pos[pick][keep] + tc[keep] * layer["zbias"], size[keep],
                                    np.clip(colour[keep] * 2.0, 0, 1), np.tile((0.0, 0.0, 1.0, 1.0), (n, 1)), np.zeros(n)))

    def _particles(self, out, sections, eye, t):
        groups = {}
        for s in sections:
            for group, pos, rows in s.data.triggers:
                groups.setdefault(group, []).append((pos, rows))
        for group, pos, rows in self.extra:
            groups.setdefault(group, []).append((pos, rows))
        budget = fx.MAX_SPRITES
        geo = []
        for group, placed in groups.items():
            origins = np.array([p for p, _r in placed], float)
            rotations = np.array([r for _p, r in placed], float)
            dist = np.linalg.norm(origins - eye, axis=1)
            for f in self.defs.layers(group):
                far = fx._num(f, "FarClip") or 100.0
                near = dist <= far
                if not near.any() or budget <= 0:
                    continue
                pos, half, colour, angle, age = fx.simulate(f, origins[near], rotations[near], t)
                if not len(pos):
                    continue
                pos, half, colour, angle, age = pos[:budget], half[:budget], colour[:budget], angle[:budget], age[:budget]
                budget -= len(pos)
                self.counts["particles"] += len(pos)
                gkey = world_geometry.geometry_key(f)
                if gkey is None and self._geo["odd"] is None:
                    self._geo["odd"] = world_geometry.odd_value(f)
                if gkey is not None:                                       # a ring (a solid) instead of a sprite
                    if self._solids is None:
                        self._solids = world_geometry.Solids(self.game_root)
                    template = self._solids.get(gkey)
                    constraint = f.get("axisconstraint")
                    label = "%s (%s)" % (template[2] if template is not None else "0x%08x" % gkey, str(constraint).replace("CONSTRAIN_PARTICLE_", ""))
                    self._geo["layers"].add(label)
                    if template is not None:
                        orbit = fx._num(f, "InitialAngleRange") != 0
                        if template[3] is not None:
                            self.world.add_textures(self._solids.textures, "emitted")
                            self._emitted.append(world_geometry.shaded(template, pos, half * 2.0, colour, angle, t=t, orbit=orbit))
                            self._geo["materials"].update(self.world.describe(part) for part in template[3][2])
                        else:
                            geo.append(world_geometry.instances(template, pos, half * 2.0, colour, angle, t=t, orbit=orbit))
                        self._geo["drawn"] += len(pos)
                    else:
                        self._geo["missing"].add(label)
                    continue
                marker = str(f.get("collectionname", "")).startswith("fxgame_icon")
                colour = particle_fx(colour, MARKER_LIGHT if marker else 1.0)      # sprites and ribbons (the rings have their own material)
                tex = f.get("texture") or {}
                key = tex.get("mEnum") if isinstance(tex, dict) else None
                key = key if isinstance(key, int) and key else DOT
                if f.get("renderlinked"):                       # a ribbon through the particles instead of one sprite each
                    verts, indices = world_geometry.ribbons(pos, half, colour, age, int(near.sum()), eye)
                    if len(indices):
                        self._emitted.append((verts, indices, [(key, 0, len(indices), -1, None)]))
                        continue
                anim = f.get("textureanimation") or {}
                uv = np.tile((0.0, 0.0, 1.0, 1.0), (len(pos), 1))
                grid = str(anim.get("AnimType", "")).lower().rsplit("x", 1) if isinstance(anim, dict) else []
                if len(grid) == 2 and grid[0][-1:].isdigit() and grid[1][:1].isdigit():
                    nx, ny = int("".join(c for c in grid[0][-2:] if c.isdigit())), int("".join(c for c in grid[1][:2] if c.isdigit()))
                    if nx > 0 and ny > 0:
                        frame = (age * float(anim.get("FPS", 0) or 0)).astype(int) % (nx * ny)
                        uv = np.stack([(frame % nx) / nx, (frame // nx) / ny, np.full(len(pos), 1.0 / nx), np.full(len(pos), 1.0 / ny)], axis=1)
                out.append((key, self.texture(key).get("blend") == 2, pos, half, colour, uv, angle))
        self._push_geometry(geo)
        g = self._geo
        if g["layers"] or g["odd"]:
            self.geometry_note = "emitted geometry: %s, %d particles drawn%s%s%s" % (
                ", ".join(sorted(g["layers"])) or "none read", g["drawn"],
                ", NOT in GLOBALB: " + " ".join(sorted(g["missing"])) if g["missing"] else "",
                ", solids read: %d" % len(self._solids.cache or {}) if self._solids is not None and self._solids.cache is not None else "",
                (", reading failed: " + self._solids.error if self._solids is not None and self._solids.error else "") +
                (", unread GeometryEmission: " + g["odd"] if g["odd"] else "") +
                (", materials: " + "; ".join(sorted(g["materials"])) if g["materials"] else ""))
        g["drawn"] = 0

    def _push_geometry(self, geo):
        if geo:
            pos = np.concatenate([g[0] for g in geo]).astype(np.float32)
            col = np.concatenate([g[1] for g in geo]).astype(np.float32)
            self.world.overlay.set("emitted geometry", (None, world_overlay.pack(pos, col)))
            self._geometry_shown = True
        elif self._geometry_shown:
            self.world.overlay.set("emitted geometry", None)
            self._geometry_shown = False

    _sphere_key = "unset"

    def _light_spheres(self, sections, eye):
        """The reach of every light near the camera as a real sphere in the overlay layer "lights": a wire sphere of far_end (dim),
        a smaller one of far_start (bright) and, with Solid fill, the translucent far_end sphere. Rebuilt only when the camera moved
        about 10 m, the loaded sections or the options changed. eye None = lights off."""
        o = self.world.options
        reach_max = float(o.get("light_distance", 250.0))
        fill = bool(o.get("fill"))
        key = None if eye is None else (tuple(sorted(id(s) for s in sections)), int(eye[0] // 10), int(eye[1] // 10), int(eye[2] // 10), reach_max, fill)
        if key == self._sphere_key:
            return
        self._sphere_key = key
        if key is None:
            self.world.overlay.set("lights", None)
            return
        rows = [light for s in sections for light in s.data.lights if math.dist(light["position"], eye) < reach_max]
        if not rows:
            self.world.overlay.set("lights", None)
            return
        pos = np.array([r["position"] for r in rows], float)
        colour = np.array([[c / 255.0 for c in r["colour"][:3]] for r in rows])
        far = np.array([max(r["far_end"], 0.1) for r in rows])
        near = np.array([r["far_start"] for r in rows])
        wire, wire_inner, mesh = _sphere_template()
        lines, cols = [], []
        for radius, template, alpha, use in ((far, wire, 0.45, np.ones(len(rows), bool)), (near, wire_inner, 0.9, (near > 0.1) & (near < far - 0.05))):
            if not use.any():
                continue
            p, r, c = pos[use], radius[use], colour[use]
            pts = template[None] * r[:, None, None, None] + p[:, None, None, :]          # (lights, lines, 2, 3)
            lines.append(pts.reshape(-1, 3))
            cols.append(np.repeat(np.concatenate([c, np.full((len(c), 1), alpha)], 1), len(template) * 2, axis=0))
        tris = None
        if fill:
            pts = mesh[None] * far[:, None, None, None] + pos[:, None, None, :]
            tri_pos = pts.reshape(-1, 3)
            tri_col = np.repeat(np.concatenate([colour, np.full((len(rows), 1), 0.10)], 1), len(mesh) * 3, axis=0)
            tris = world_overlay.pack(tri_pos.astype(np.float32), tri_col.astype(np.float32))
        self.world.overlay.set("lights", (world_overlay.pack(np.concatenate(lines).astype(np.float32), np.concatenate(cols).astype(np.float32)), tris))

    def _lights(self, out, sections, eye):
        """Light-pack lights: a dot (bigger for a stronger light) and a row of dots along the direction of a directed light; the
        range spheres are 3D, in the overlay layer (_light_spheres)."""
        o = self.world.options
        reach_max = float(o.get("light_distance", 250.0))
        rows = [light for s in sections for light in s.data.lights if math.dist(light["position"], eye) < reach_max]
        if not rows:
            return
        n = len(rows)
        pos = np.array([r["position"] for r in rows], float)
        colour = np.array([[c / 255.0 for c in r["colour"][:3]] + [1.0] for r in rows])
        self.counts["lights"] = n
        uv, zero = np.tile((0.0, 0.0, 1.0, 1.0), (n, 1)), np.zeros(n)
        strength = np.array([float(r["intensity"]) for r in rows])
        out.append((DOT, True, pos, np.clip(0.4 + 0.2 * strength, 0.4, 1.4), colour, uv, zero))
        far = np.array([max(r["far_end"], 0.1) for r in rows])
        direction = np.array([r["direction"] for r in rows], float)
        length = np.linalg.norm(direction, axis=1)
        directed = length > 0.01
        if directed.any():
            unit = direction[directed] / length[directed][:, None]
            step = np.clip(far[directed] * 0.12, 0.5, 3.0)
            for k in range(1, 7):                                  # dots along the way the light points, getting smaller
                m = int(directed.sum())
                out.append((DOT, True, pos[directed] + unit * (step * k)[:, None], np.full(m, 0.30 - 0.03 * k),
                            colour[directed] * (1.0, 1.0, 1.0, 0.9), uv[:m], zero[:m]))
        chosen = self.world.selected
        if chosen and chosen[0] == "light" and chosen[1] in self.world.sections:     # a white ring round the clicked one
            mark = self.world.sections[chosen[1]].data.lights[chosen[2]]["position"]
            out.append((RING, True, np.array([mark], float), np.array([1.2]), np.ones((1, 4)), uv[:1], zero[:1]))

    # ------------------------------------------------------------------------------------- frame
    def animated(self):
        o = self.world.options
        return ((o["emitters"] or bool(self.extra)) and self.counts["particles"] > 0) or (o["flares"] and self.counts["flares"] > 0)

    def draw(self, rp, cam, view_proj, sections):
        o, d, w = self.world.options, self.world.device, self.wgpu
        eye, forward, right, up = [np.array(v, float) for v in cam.basis()]
        t = time.time() - self.started
        self.counts = dict(flares=0, particles=0, lights=0)
        out = []
        self._emitted = []
        if o["flares"]:
            self._flares(out, sections, eye, forward, t)
        if o["emitters"] or self.extra:
            self._particles(out, sections if o["emitters"] else [], eye, t)
        else:
            self._push_geometry([])
        if o["lights"]:
            self._lights(out, sections, eye)
        self._light_spheres(sections, eye if o["lights"] else None)
        self.world.draw_emitted(rp, self._emitted, t)
        if not out:
            return
        total = sum(len(x[2]) for x in out)
        data = np.zeros(total, fx.SPRITE)
        keys, add, i = np.zeros(total, np.int64), np.zeros(total, bool), 0
        for key, additive, pos, half, colour, uv, angle in out:
            n = len(pos)
            part = data[i:i + n]
            part["pos"], part["half"], part["colour"], part["uv"], part["angle"] = pos, half, colour, uv, angle
            keys[i:i + n], add[i:i + n] = key, additive
            i += n
        # blended sprites back to front first, then the additive ones (their order does not matter) by texture
        depth = (data["pos"] - eye.astype(np.float32)) @ forward.astype(np.float32)
        order = np.lexsort((np.where(add, keys, -depth), add))
        data, keys, add = data[order], keys[order], add[order]
        if data.nbytes > self.buffer_size:
            self.buffer_size = max(data.nbytes, 2 * self.buffer_size, 1 << 18)
            self.buffer = d.create_buffer(size=self.buffer_size, usage=w.BufferUsage.VERTEX | w.BufferUsage.COPY_DST)
        d.queue.write_buffer(self.buffer, 0, data.tobytes())
        view = np.zeros(24, np.float32)
        view[:16] = np.ascontiguousarray(view_proj.T, np.float32).reshape(-1)
        view[16:19], view[20:23] = right, up
        d.queue.write_buffer(self.view_buf, 0, view.tobytes())
        rp.set_bind_group(0, self.view_group)
        rp.set_vertex_buffer(0, self.buffer)
        starts = np.nonzero(np.r_[True, (keys[1:] != keys[:-1]) | (add[1:] != add[:-1])])[0]
        for a, b in zip(starts, np.r_[starts[1:], total]):
            rp.set_pipeline(self.pipelines[bool(add[a])])
            rp.set_bind_group(1, self.texture(int(keys[a]))["group"])
            rp.draw(6, int(b - a), 0, int(a))

