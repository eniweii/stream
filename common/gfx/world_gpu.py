"""The streamed world on the GPU: every solid and texture once, a list of placements per section, and a recorded draw list (render
bundle) per section, so that a frame costs Python almost nothing. Sections outside the view are skipped.

Each material is drawn by its effect's own shader, translated from the game's exe (common/shaders/build); what the game would set at
run time is given here: VertexPower and Brightness (settings), no headlights, a flat sky colour where the game has a reflection, and
this renderer's distance fog in place of the game's. Blending and the alpha test come from the texture, like in the game (_kind). Without built shaders, or for an effect that could not be translated, a plain
built-in shader draws diffuse * pow(vertex colour, VertexPower) * Brightness."""
import json
import os
import time

import numpy as np

from ..shaders.build import ALPHA_IS_NOT_OPACITY, ROAD_EFFECT, SKY_EFFECTS
from ..tracks import scenery, texture_anim, world_anim
from . import world_data, world_env, world_mirror, world_overlay, world_pick
from .world_sprites import Sprites

SHADER = """
struct Globals {
    view_proj : mat4x4<f32>,
    eye : vec4<f32>,
    fog_colour : vec4<f32>,     // rgb, a = fog on
    params : vec4<f32>,         // vertex power, brightness, fog per metre, textured
    scroll : vec4<f32>,         // texture offset x, y and scale z, w (0 = none): what moves on its own
};
@group(0) @binding(0) var<uniform> g : Globals;
@group(1) @binding(0) var tex : texture_2d<f32>;
@group(1) @binding(1) var samp : sampler;

struct VOut {
    @builtin(position) pos : vec4<f32>,
    @location(0) colour : vec4<f32>,
    @location(1) uv : vec2<f32>,
    @location(2) fog : f32,
};

@vertex
fn vs(@location(0) p : vec3<f32>, @location(2) uv : vec2<f32>, @location(3) bgra : vec4<f32>,
      @location(5) c0 : vec4<f32>, @location(6) c1 : vec4<f32>, @location(7) c2 : vec4<f32>) -> VOut {
    let h = vec4<f32>(p, 1.0);
    let w = vec3<f32>(dot(h, c0), dot(h, c1), dot(h, c2));
    var o : VOut;
    o.pos = g.view_proj * vec4<f32>(w, 1.0);
    o.colour = vec4<f32>(pow(bgra.zyx, vec3<f32>(g.params.x)) * g.params.y, bgra.w);
    o.uv = select(uv, uv * g.scroll.zw, g.scroll.z != 0.0) + g.scroll.xy;
    o.fog = 1.0 - (1.0 - exp(-distance(w, g.eye.xyz) * g.params.z)) * g.fog_colour.a;
    return o;
}

fn shade(i : VOut, t : vec4<f32>) -> vec4<f32> {
    var base = vec3<f32>(0.5);
    if (g.params.w > 0.5) {
        base = t.rgb;
    }
    return vec4<f32>(mix(g.fog_colour.rgb, base * i.colour.rgb, i.fog), t.a * i.colour.a);
}

@fragment
fn fs(i : VOut) -> @location(0) vec4<f32> {
    return vec4<f32>(shade(i, textureSample(tex, samp, i.uv)).rgb, 1.0);
}

@fragment
fn fs_cutout(i : VOut) -> @location(0) vec4<f32> {
    let t = textureSample(tex, samp, i.uv);
    let c = shade(i, t);
    if (t.a < 0.4) {
        discard;
    }
    return vec4<f32>(c.rgb, 1.0);
}

@fragment
fn fs_blend(i : VOut) -> @location(0) vec4<f32> {
    return shade(i, textureSample(tex, samp, i.uv));
}

@fragment
fn fs_wire(i : VOut) -> @location(0) vec4<f32> {
    return vec4<f32>(190.0 / 255.0, 200.0 / 255.0, 215.0 / 255.0, 1.0);
}

@fragment
fn fs_select(i : VOut) -> @location(0) vec4<f32> {
    return vec4<f32>(1.0, 0.6, 0.1, 1.0);
}
"""

SKY = (110, 130, 160)

VERTEX_LAYOUT = [
    dict(array_stride=52, attributes=[dict(format=f, offset=o, shader_location=i) for i, (f, o) in enumerate(
        (("float32x3", 0), ("float32x3", 12), ("float32x2", 24), ("unorm8x4", 32), ("float32x4", 36)))]),
    dict(array_stride=48, step_mode="instance", attributes=[dict(format="float32x4", offset=16 * i, shader_location=5 + i) for i in range(3)])]
KINDS = ("opaque", "cutout", "blend", "add", "subtract", "sky")
FAR_AWAY = (0.0, 0.0, -1.0e6, 1.0)          # headlights: placed where they light nothing
MOTION_MARGIN = 50.0                        # metres added around the places a moving object reaches, for the view test


def _kind(effect, texture):
    """How a material is drawn, by the game's own rule (texture::render_state::initialize, as in Hyperlinked): blending only when the
    texture has a blend type, the alpha test only for punch-through. An alpha with neither is a mask for something else and the
    surface is solid, whatever its alpha usage says."""
    if effect in SKY_EFFECTS:
        return "sky"
    if texture is None:
        return "opaque"
    blend = texture.get("blend", 0)
    if blend > 0:
        return {2: "add", 3: "subtract", 6: "add"}.get(blend, "blend")
    return "cutout" if texture["usage"] == 1 else "opaque"


MIRROR_W, MIRROR_H = 1024, 512            # the road mirror, whatever the size of the window


class _Loaded(object):
    def __init__(self, data):
        self.data = data            # world_data.Section without its mesh and texture bytes
        self.bundles = None         # (opaque bundle or None, blended bundle or None)
        self.instances = None
        self.live = ([], [])        # parts that are drawn every frame (they scroll or swap frames): (kind, mesh, i0, ni, first, count, effect, texture, normal)
        self.source = None          # for every row of the instance buffer, the instance of the section it is
        self.moving = []            # [(row, world_anim node)] of the instances that move
        self.moving_version = -1    # the WorldGpu.anim_version the list was made for
        self.lo, self.hi = data.lo, data.hi     # what the view test uses: the instances and what moves of them
        self.drawn = self.triangles = self.draws = 0
        self.mirror = (None, None)  # the draw lists of the mirror pass: all but the roads
        self.roads = None           # (rows, solid hashes, world xy lo, world xy hi) of the instances with a road part
        self.flares = Sprites.place(data, {})
        self.missing_solids = set()
        self.missing_textures = set()
        self.nbytes = 0


class WorldGpu(object):
    def __init__(self, renderer):
        import wgpu
        self.wgpu, self.r = wgpu, renderer
        d = self.device = renderer.device
        self.has_bc = "texture-compression-bc" in d.features
        self.module = d.create_shader_module(code=SHADER)
        self.globals_buf = d.create_buffer(size=128, usage=wgpu.BufferUsage.UNIFORM | wgpu.BufferUsage.COPY_DST)
        layout = d.create_bind_group_layout(entries=[dict(binding=0, visibility=wgpu.ShaderStage.VERTEX | wgpu.ShaderStage.FRAGMENT,
                                                          buffer=dict(type="uniform"))])
        self.g_group = d.create_bind_group(layout=layout, entries=[dict(binding=0, resource=dict(buffer=self.globals_buf, offset=0, size=128))])
        self.g_layout = layout
        pl = d.create_pipeline_layout(bind_group_layouts=[layout, renderer.t_layout])
        self.builtin_layout = pl
        self.builtin = {}
        for kind in KINDS:
            self.builtin[kind] = self._pipeline(pl, self.module, "vs", self.module, {"opaque": "fs", "cutout": "fs_cutout"}.get(kind, "fs_blend"), kind)
        # view mode other than textured: the built-in shader only, as solid or as lines
        self.view_mode = "textured"
        self.wire = self._pipeline(pl, self.module, "vs", self.module, "fs_wire", "opaque", lines=True)
        self.select = self._pipeline(pl, self.module, "vs", self.module, "fs_select", "select", lines=True)
        self.selected = None        # (section number, instance index) of the clicked object
        self.group_names = {}       # (scenery section, instance) -> [(override group, flags it sets)], from the region file
        self.effects = {}           # effect number -> translated shader (pipelines, constants)
        self.shader_notes = []
        self.shader_path = ""
        self.materials = {}         # (effect, diffuse, normal) -> bind group of the effect's textures
        self.flat = {}
        self.meshes = {}            # solid hash -> dict(vbuf, ibuf, parts, owners, nbytes)
        self.textures = {}          # texture hash -> dict(group, usage, owners, nbytes)
        self.sections = {}          # number -> _Loaded
        self.options = dict(lod=0, show_hidden=False, power=1.0, brightness=2.0, fog=True, fog_distance=1500.0, reflection=0.3, shaders="",
                            flares=True, emitters=True, lights=False, animations=True, texture_anim=True, sky="", moon="", mirror=True,
                            light_distance=250.0, fill=False)
        self.visible_sections = 0
        self.started = time.time()
        self.anim_nodes = {}        # section number -> world_anim nodes it holds
        self.anim_bank = world_anim.WorldAnimBank()
        self.anim_version = 0       # counts the changes of the bank: the lists of moving instances are made again
        self.tex_anims = {}         # section number -> frame-swap packs
        self.frame_slots = {}       # texture key -> (FrameAnim, slot): the textures that take part in a frame swap
        self.scroll_buffers = {}    # (effect or -1, texture key) -> dict(buffer, group): the constants of a texture that scrolls
        self.globals_data = np.zeros(32, np.float32)
        self.frame_id = 0
        self.clock = 0.0
        self.markers = {}           # solid hash -> dict(rows, owners): flare markers, shared like the models
        self.sprites = Sprites(self)
        self.overlay = world_overlay.Overlay(self)      # line layers sent by the viewer (lanes, collision walls)
        self.mirror_view = None     # what the road's MISCMAP1 shows: the scene mirrored in the road, drawn first in every frame
        self.mirror_target = None
        self.mirror_plane = None    # (x, y, height, roads version) of the road under the camera, last found
        self.frame_roads = 0        # counts the draw lists made: the roads may have changed
        self.timing = dict(record=0.0, records=0, add=0.0, adds=0)      # seconds spent, for the status line
        self.env_keys = {}          # name -> texture key: sky textures of GLOBAL, kept as long as the world is open
        self.env_cube = None        # view of the window reflection as a cube map (the glass effect's ENVIROMAP)

    def _pipeline(self, layout, vs_module, vs_entry, fs_module, fs_entry, kind, lines=False):
        target = dict(format="rgba8unorm")
        if kind in ("blend", "add", "subtract", "sky"):
            src, dst = {"add": ("src-alpha", "one"), "subtract": ("zero", "one-minus-src")}.get(kind, ("src-alpha", "one-minus-src-alpha"))
            target["blend"] = dict(color=dict(src_factor=src, dst_factor=dst, operation="add"),
                                   alpha=dict(src_factor="one", dst_factor="one-minus-src-alpha", operation="add"))
        return self.device.create_render_pipeline(
            layout=layout, vertex=dict(module=vs_module, entry_point=vs_entry, buffers=VERTEX_LAYOUT),
            primitive=dict(topology="line-list" if lines else "triangle-list", cull_mode="none"),
            depth_stencil=dict(format="depth32float", depth_write_enabled=kind in ("opaque", "cutout"),
                               depth_compare="always" if kind == "select" else "less-equal"),
            multisample=dict(count=1), fragment=dict(module=fs_module, entry_point=fs_entry, targets=[target]))

    # ------------------------------------------------------------------------------------- the game's shaders
    def load_shaders(self, folder):
        """Pipelines of the effects in folder/index.json (written by common/shaders/build). '' = the built-in shader only."""
        self.effects, self.materials, self.shader_notes, self.shader_path = {}, {}, [], folder
        for s in self.sections.values():
            s.bundles = None
        if not folder:
            return
        try:
            with open(os.path.join(folder, "index.json"), encoding="utf-8") as f:
                index = json.load(f)
        except (OSError, ValueError) as exc:
            self.shader_notes.append("shaders: %s" % exc)
            return
        for number, info in index.get("effects", {}).items():
            try:
                self.effects[int(number)] = self._effect(folder, info)
            except Exception as exc:
                self.shader_notes.append("%s: %s" % (info.get("name"), str(exc)[:200]))
        self._write_constants()

    def _effect(self, folder, info):
        w, d = self.wgpu, self.device
        with open(os.path.join(folder, info["file"]), encoding="utf-8") as f:
            module = d.create_shader_module(code=f.read())
        both = w.ShaderStage.VERTEX | w.ShaderStage.FRAGMENT
        samplers = sorted((int(r), name, kind) for r, (name, kind) in info["samplers"].items())
        g_layout = d.create_bind_group_layout(entries=[dict(binding=0, visibility=both, buffer=dict(type="uniform"))])
        t_layout = d.create_bind_group_layout(entries=[dict(binding=0, visibility=w.ShaderStage.FRAGMENT, sampler=dict(type="filtering"))] + [
            dict(binding=r + 1, visibility=w.ShaderStage.FRAGMENT, texture=dict(sample_type="float", view_dimension=kind))
            for r, _n, kind in samplers])
        c_layout = d.create_bind_group_layout(entries=[dict(binding=0, visibility=w.ShaderStage.VERTEX, buffer=dict(type="uniform")),
                                                       dict(binding=1, visibility=w.ShaderStage.FRAGMENT, buffer=dict(type="uniform"))])
        layout = d.create_pipeline_layout(bind_group_layouts=[g_layout, t_layout, c_layout])
        usage = w.BufferUsage.UNIFORM | w.BufferUsage.COPY_DST
        buffers = [d.create_buffer(size=16 * info[k], usage=usage) for k in ("vs_size", "ps_size")]
        constants = d.create_bind_group(layout=c_layout, entries=[dict(binding=i, resource=dict(buffer=b, offset=0, size=b.size))
                                                                  for i, b in enumerate(buffers)])
        frame = d.create_bind_group(layout=g_layout, entries=[dict(binding=0, resource=dict(buffer=self.globals_buf, offset=0, size=112))])
        pipes = dict((kind, self._pipeline(layout, module, "vs_main", module,
                                           {"opaque": "fs_opaque", "cutout": "fs_cutout"}.get(kind, "fs_blend"), kind)) for kind in KINDS)
        return dict(info=info, pipes=pipes, t_layout=t_layout, c_layout=c_layout, samplers=samplers, buffers=buffers, constants=constants, frame=frame,
                    vs_data=np.zeros(info["vs_size"] * 4, np.float32))

    def _write_constants(self):
        """The values the game sets at run time, by constant name. Per-object matrices are worked out inside the shaders."""
        o = self.options
        fog = [c / 255.0 for c in SKY] + [1.0]
        values = {"cvVertexPowerBrightness": [o["power"], o["brightness"], 0.0, 0.0], "cfFogEnable": [0.0] * 4, "cvFogColour": fog,
                  "cvFogValue": [1.0e6, 0.0, 0.0, 1.0], "cfSurfaceReflection": [o["reflection"]] * 4, "cfMipMapBias": [0.0] * 4,
                  "cavWorldHeadlightPosition": FAR_AWAY * 2, "cavWorldHeadlightDirection": (0.0, 0.0, -1.0, 0.0) * 2,
                  "cavWorldHeadlightUpDirection": (0.0, 1.0, 0.0, 0.0) * 2, "cfSkyFogFalloff": [0.001, 0.0, 0.0, 0.0]}
        for e in self.effects.values():
            info = e["info"]
            for stage, buf in zip(("vs", "ps"), e["buffers"]):
                data = np.zeros(info[stage + "_size"] * 4, np.float32)
                for name, (reg, count) in info[stage].items():
                    v = values.get(name, info["defaults"].get(name))
                    if v is None:
                        continue
                    v = list(v)[:count * 4]
                    start = reg * 4
                    n = max(0, min(len(v), len(data) - start))
                    data[start:start + n] = v[:n]
                self.device.queue.write_buffer(buf, 0, data.tobytes())
                if stage == "vs":
                    e["vs_data"] = data

    def _flat(self, name):
        """1x1 textures for what the game would bind there."""
        if name not in self.flat:
            w, d = self.wgpu, self.device
            rgba = {"white": (128, 128, 128, 255), "normal": (128, 128, 255, 255), "black": (0, 0, 0, 0),
                    "mirror": SKY + (0,), "cube": SKY + (255,)}[name]
            layers = 6 if name == "cube" else 1
            tex = d.create_texture(size=(1, 1, layers), format="rgba8unorm", usage=w.TextureUsage.TEXTURE_BINDING | w.TextureUsage.COPY_DST)
            for i in range(layers):
                if name == "cube":          # stand-in for the environment map: faces +x -x +y -y +z -z, the game's y is up
                    shade = 1.0 if i == 2 else (0.15 if i == 3 else 0.45)
                    rgba = tuple(int(c * shade) for c in SKY) + (255,)
                d.queue.write_texture(dict(texture=tex, mip_level=0, origin=(0, 0, i)), bytes(rgba), dict(offset=0, bytes_per_row=4, rows_per_image=1), (1, 1, 1))
            self.flat[name] = tex.create_view(dimension="cube") if name == "cube" else tex.create_view()
        return self.flat[name]

    def _material(self, effect, diffuse, normal):
        key = (effect, diffuse, normal)
        if key not in self.materials:
            e = self.effects[effect]
            entries = [dict(binding=0, resource=self.r.sampler)]
            for reg, name, kind in e["samplers"]:
                if kind == "cube":
                    view = self.env_cube if name.startswith("ENVIROMAP") and self.env_cube is not None else self._flat("cube")
                elif name.startswith("DIFFUSEMAP"):
                    view = self.textures[diffuse]["view"] if diffuse in self.textures else self._flat("white")
                elif name.startswith("NORMALMAP"):
                    view = self.textures[normal]["view"] if normal in self.textures else self._flat("normal")
                elif name.startswith("MISCMAP1") and effect == ROAD_EFFECT:
                    view = self._mirror() if self.options["mirror"] else self._flat("mirror")
                elif name.startswith("MISCMAP1") and effect in ALPHA_IS_NOT_OPACITY:
                    view = self._flat("mirror")
                elif name.startswith("MISCMAP1") and effect in SKY_EFFECTS:         # the moon: looked up around a fixed direction
                    moon = self.env_keys.get(self.options["moon"]) or self._moon_key()
                    view = self.textures[moon]["view"] if moon in self.textures and self.options["moon"] != "none" else self._flat("black")
                else:
                    view = self._flat("black")
                entries.append(dict(binding=reg + 1, resource=view))
            self.materials[key] = self.device.create_bind_group(layout=e["t_layout"], entries=entries)
        return self.materials[key]

    def _moon_key(self):
        names = sorted(n for n in self.env_keys if "MOON" in n)
        return self.env_keys[names[0]] if names else None

    def _mirror(self):
        """The texture the mirror pass draws into (made once, whatever the window size: it is looked up by screen position)."""
        if self.mirror_view is None:
            w = self.wgpu
            self.mirror_target = (
                self.device.create_texture(size=(MIRROR_W, MIRROR_H, 1), format="rgba8unorm",
                                           usage=w.TextureUsage.RENDER_ATTACHMENT | w.TextureUsage.TEXTURE_BINDING),
                self.device.create_texture(size=(MIRROR_W, MIRROR_H, 1), format="depth32float", usage=w.TextureUsage.RENDER_ATTACHMENT))
            self.mirror_view = self.mirror_target[0].create_view()
        return self.mirror_view

    def _texture(self, d):
        w, dev = self.wgpu, self.device
        fmt, block, levels = d["format"], d["block"], d["levels"]
        if block and not self.has_bc:
            return None
        if not block and len(levels) == 1 and max(d["w"], d["h"]) > 1:
            from .gpu import _box_down
            cur = np.frombuffer(levels[0][0], np.uint8).reshape(d["h"], d["w"], 4)
            levels = list(levels)
            while max(cur.shape[:2]) > 1:
                cur = _box_down(cur)
                levels.append((cur.tobytes(), cur.shape[1], cur.shape[0]))
        tex = dev.create_texture(size=(d["w"], d["h"], 1), mip_level_count=len(levels), format=fmt,
                                 usage=w.TextureUsage.TEXTURE_BINDING | w.TextureUsage.COPY_DST)
        total = 0
        for level, (raw, lw, lh) in enumerate(levels):
            if block:
                bw, bh = max(1, (lw + 3) // 4), max(1, (lh + 3) // 4)
                size, row, rows = (bw * 4, bh * 4, 1), bw * block, bh
            else:
                size, row, rows = (lw, lh, 1), lw * 4, lh
            dev.queue.write_texture(dict(texture=tex, mip_level=level, origin=(0, 0, 0)), raw, dict(offset=0, bytes_per_row=row, rows_per_image=rows), size)
            total += len(raw)
        view = tex.create_view()
        group = dev.create_bind_group(layout=self.r.t_layout, entries=[dict(binding=0, resource=view), dict(binding=1, resource=self.r.sampler)])
        return dict(group=group, view=view, name=d.get("name", ""), usage=d["usage"], blend=d.get("blend", 0), scroll=d.get("scroll"), owners=set(), nbytes=total)

    def add_textures(self, found, owner):
        """found: {hash: world_data texture dict}. Uploaded once and kept while the world is open."""
        for h, d in found.items():
            if h not in self.textures:
                t = self._texture(d)
                if t is None:
                    continue
                self.textures[h] = t
            self.textures[h]["owners"].add(owner)

    def describe(self, part):
        """How a part of an emitted solid is drawn, for the status line."""
        tex_hash, _i0, _ni, effect, _normal = part
        t = self.textures.get(tex_hash)
        return "effect %d (%s shader), %s%s" % (effect, "game" if effect in self.effects else "plain", _kind(effect, t),
                                                "" if t is not None else ", texture missing")

    def draw_emitted(self, rp, batches, t):
        """Emitted solids and ribbons: [(vertices, indices, parts)] already in world space, through the same pipelines as the world's
        materials (effect -1 = the plain shader with a particle texture)."""
        if not batches:
            return
        w, dev = self.wgpu, self.device
        same = dev.create_buffer_with_data(data=np.eye(3, 4, dtype=np.float32).tobytes(), usage=w.BufferUsage.VERTEX)
        for verts, indices, parts in batches:
            vbuf = dev.create_buffer_with_data(data=verts.tobytes(), usage=w.BufferUsage.VERTEX)
            ibuf = dev.create_buffer_with_data(data=indices.tobytes(), usage=w.BufferUsage.INDEX)
            for tex_hash, i0, ni, effect, normal in parts:
                tex = self.sprites.texture(tex_hash) if effect < 0 else self.textures.get(tex_hash)
                kind = _kind(effect, tex)
                e = self.effects.get(effect) if self.view_mode == "textured" else None
                scroll = (tex or {}).get("scroll")
                if e is not None:
                    pipe = e["pipes"][kind]
                    groups = (e["frame"], self._material(effect, tex_hash, normal),
                              e["constants"] if scroll is None else self._scroll_group(effect, tex_hash, scroll, t, e))
                else:
                    pipe = self.builtin[kind]
                    groups = (self.g_group if scroll is None else self._scroll_group(-1, tex_hash, scroll, t, None),
                              tex["group"] if tex else self.r.default_group[0], None)
                rp.set_pipeline(pipe)
                for slot, group in enumerate(groups):
                    if group is not None:
                        rp.set_bind_group(slot, group)
                rp.set_vertex_buffer(0, vbuf)
                rp.set_vertex_buffer(1, same)
                rp.set_index_buffer(ibuf, "uint32")
                rp.draw_indexed(ni, 1, i0, 0, 0)

    def set_environment(self, found):
        """found: world_env.scan(). The sky textures, ready to be chosen."""
        for name, (key, d, _where) in found.items():
            if "SKY" not in name or "faces" in d:
                continue
            if key not in self.textures:
                t = self._texture(d)
                if t is None:
                    continue
                self.textures[key] = t
            self.textures[key]["owners"].add("env")
            self.env_keys[name] = key
        window = found.get("WINDOWREFLECTION")
        self.env_cube = None
        if window:
            try:
                d = window[1]
                if "faces" not in d and d["w"] != d["h"]:           # the cube map of glass needs square sides: a 2:1 picture is read as a sphere
                    d = world_env.cube_from_equirect(d)
                self.env_cube = self._cube(d)
            except Exception as exc:
                self.shader_notes.append("window reflection: %s: %s" % (type(exc).__name__, str(exc)[:80]))
        self.materials.clear()
        if self.env_cube is None:
            self.shader_notes.append("no WINDOWREFLECTION in GLOBAL: glass shows a flat stand-in")
        for s in self.sections.values():
            s.bundles = None

    def _cube(self, d):
        """A cube map view of an environment texture; a flat picture is put on all six sides. None when the device cannot."""
        w, dev = self.wgpu, self.device
        if d["block"] and not self.has_bc:
            return None
        faces = d.get("faces") or [d["levels"]] * 6
        tex = dev.create_texture(size=(d["w"], d["h"], 6), mip_level_count=len(faces[0]), format=d["format"],
                                 usage=w.TextureUsage.TEXTURE_BINDING | w.TextureUsage.COPY_DST)
        for face, levels in enumerate(faces):
            for level, (raw, lw, lh) in enumerate(levels):
                if d["block"]:
                    bw, bh = max(1, (lw + 3) // 4), max(1, (lh + 3) // 4)
                    size, row, rows = (bw * 4, bh * 4, 1), bw * d["block"], bh
                else:
                    size, row, rows = (lw, lh, 1), lw * 4, lh
                dev.queue.write_texture(dict(texture=tex, mip_level=level, origin=(0, 0, face)), raw,
                                        dict(offset=0, bytes_per_row=row, rows_per_image=rows), size)
        return tex.create_view(dimension="cube")

    def add(self, section):
        """Upload a decoded section. Sections that were waiting for something it brings are recorded again."""
        w, dev, n = self.wgpu, self.device, section.number
        new_solids, new_textures = set(), set()
        for h, d in section.textures.items():
            if h not in self.textures:
                t = self._texture(d)
                if t is not None:
                    self.textures[h] = t
                    new_textures.add(h)
        for h, (verts, indices, parts) in section.meshes.items():
            if h not in self.meshes:
                self.meshes[h] = dict(vbuf=dev.create_buffer_with_data(data=verts.tobytes(), usage=w.BufferUsage.VERTEX),
                                      ibuf=dev.create_buffer_with_data(data=indices.tobytes(), usage=w.BufferUsage.INDEX),
                                      parts=parts, owners=set(), nbytes=verts.nbytes + indices.nbytes,
                                      name=section.solid_names.get(h, ""), pos=np.array(verts["pos"]), indices=indices, lines=None)
                new_solids.add(h)
        new_markers = set()
        for h, rows in section.markers.items():
            if h not in self.markers:
                self.markers[h] = dict(rows=rows, owners=set())
                new_markers.add(h)
            self.markers[h]["owners"].add(n)
        for h in section.solid_hashes:
            if h in self.markers:
                self.markers[h]["owners"].add(n)
            if h in self.meshes:
                self.meshes[h]["owners"].add(n)
        for h in section.texture_hashes:
            if h in self.textures:
                self.textures[h]["owners"].add(n)
        section.meshes, section.textures, section.markers = {}, {}, {}
        self._forget(new_textures)
        if new_markers:
            for other in self.sections.values():
                if len(other.data.info_index) and np.isin(other.data.info_keys[:, 2], list(new_markers)).any():
                    other.bundles = None
        for other in self.sections.values():
            if other.missing_solids & new_solids or other.missing_textures & new_textures:
                other.bundles = None
        self.sections[n] = _Loaded(section)
        if section.tex_anims:
            self.tex_anims[n] = section.tex_anims
            self._frames_changed()
        if section.anim_nodes:
            self.anim_nodes[n] = section.anim_nodes
            self._anim_changed()

    def remove(self, number):
        if self.tex_anims.pop(number, None) is not None:
            self._frames_changed()
        if self.anim_nodes.pop(number, None) is not None:
            self._anim_changed()
        if self.sections.pop(number, None) is None:
            return
        for h in list(self.markers):
            self.markers[h]["owners"].discard(number)
            if not self.markers[h]["owners"]:
                del self.markers[h]
        gone = set()
        for store in (self.meshes, self.textures):
            for h in list(store):
                store[h]["owners"].discard(number)
                if not store[h]["owners"]:
                    del store[h]
                    if store is self.textures:
                        gone.add(h)
        self._forget(gone)

    def _forget(self, textures):
        if textures:
            for key in [k for k in self.materials if k[1] in textures or k[2] in textures]:
                del self.materials[key]

    def set_options(self, options):
        rebuild = any(k in options and options[k] != self.options[k] for k in ("lod", "show_hidden", "animations", "sky", "moon", "mirror"))
        if any(k in options and options[k] != self.options[k] for k in ("moon", "mirror")):
            self.materials.clear()
        options = dict(options)
        reload = options.pop("reload", False)
        self.options.update(options)
        if reload or self.options["shaders"] != self.shader_path:
            self.load_shaders(self.options["shaders"])
        else:
            self._write_constants()
        if rebuild:
            for s in self.sections.values():
                s.bundles = None

    def nbytes(self):
        return (sum(m["nbytes"] for m in self.meshes.values()) + sum(t["nbytes"] for t in self.textures.values()) +
                sum(s.nbytes for s in self.sections.values()))

    # ------------------------------------------------------------------------------------- draw lists
    def _record(self, s):
        t0 = time.time()
        try:
            self._record_section(s)
        finally:
            self.timing["record"] += time.time() - t0
            self.timing["records"] += 1

    def _record_section(self, s):
        world_data.gate(s.data, self.group_names)
        self.frame_roads += 1
        self._mirror()
        trans, groups, missing, s.source = world_data.batches(s.data, self.meshes, self.options["lod"], self.options["show_hidden"], True)
        s.moving, s.moving_version = [], -1
        s.missing_solids, s.missing_textures = missing, set()
        s.drawn = s.triangles = s.draws = s.nbytes = 0
        s.live = ([], [])
        s.trans = trans
        textured, wire = self.view_mode == "textured", self.view_mode == "wire"
        s.flares = Sprites.place(s.data, {h: m["rows"] for h, m in self.markers.items()})
        s.bundles = (None, None)
        s.mirror, s.roads = (None, None), None
        if not groups:
            return
        s.roads = world_mirror.road_boxes(self.meshes, groups, trans)
        s.instances = self.device.create_buffer_with_data(data=trans.tobytes(), usage=self.wgpu.BufferUsage.VERTEX | self.wgpu.BufferUsage.COPY_DST)
        s.nbytes = trans.nbytes
        todo = dict((k, []) for k in KINDS)
        for h, first, count in groups:
            mesh = self.meshes[h]
            s.drawn += count
            for tex_hash, i0, ni, effect, normal in mesh["parts"]:
                if effect in SKY_EFFECTS and self.options["sky"] in self.env_keys:      # the chosen sky instead of the dome's own
                    tex_hash = self.env_keys[self.options["sky"]]
                t = self.textures.get(tex_hash)
                if t is None and tex_hash:
                    s.missing_textures.add(tex_hash)
                kind = _kind(effect, t)
                e = self.effects.get(effect) if textured else None
                if not textured:
                    if effect in SKY_EFFECTS:           # a solid or wire dome would only hide the background
                        continue
                    if wire or kind != "cutout":
                        kind = "opaque"
                elif tex_hash in self.frame_slots or (t is not None and t.get("scroll")):
                    if effect in ALPHA_IS_NOT_OPACITY and e is None:
                        kind = "opaque"
                    s.live[kind not in ("opaque", "cutout")].append((kind, mesh, i0, ni, first, count, effect, tex_hash, normal))
                    s.triangles += ni // 3 * count
                    continue
                if e is not None:
                    if normal and normal not in self.textures and any(n.startswith("NORMALMAP") for _r, n, _k in e["samplers"]):
                        s.missing_textures.add(normal)
                    state = (e["pipes"][kind], e["frame"], self._material(effect, tex_hash, normal), e["constants"])
                else:
                    if effect in ALPHA_IS_NOT_OPACITY:      # the plain shader would blend with the reflection mask
                        kind = "opaque"
                    state = (self.wire if wire else self.builtin[kind], self.g_group, t["group"] if t else self.r.default_group[0], None)
                if wire:                                # three lines, six indices, per triangle
                    todo[kind].append((state, mesh, i0 * 2, ni * 2, first, count, effect == ROAD_EFFECT))
                else:
                    todo[kind].append((state, mesh, i0, ni, first, count, effect == ROAD_EFFECT))
                s.triangles += ni // 3 * count

        def bundle(kinds, mirror=False):
            if not any(todo[k] for k in kinds):
                return None
            enc = self.device.create_render_bundle_encoder(color_formats=["rgba8unorm"], depth_stencil_format="depth32float")
            enc.set_vertex_buffer(1, s.instances)
            for k in kinds:
                last_state, last_mesh = (None, None, None, None), None
                for state, mesh, i0, ni, first, count, road in sorted(todo[k], key=lambda x: (id(x[0][0]), id(x[1]), id(x[0][2]))):
                    if mirror and road:                 # the road is what shows the mirror: it cannot be in it
                        continue
                    if state[0] is not last_state[0]:           # another pipeline: every group again
                        enc.set_pipeline(state[0])
                        last_state = (state[0], None, None, None)
                    for slot in (0, 1, 2):
                        group = state[slot + 1]
                        if group is not None and group is not last_state[slot + 1]:
                            enc.set_bind_group(slot, group)
                    last_state = state
                    if mesh is not last_mesh:
                        enc.set_vertex_buffer(0, mesh["vbuf"])
                        enc.set_index_buffer(self._lines(mesh) if wire else mesh["ibuf"], "uint32")
                        last_mesh = mesh
                    enc.draw_indexed(ni, count, i0, 0, first)
                    s.draws += 0 if mirror else 1
            return enc.finish()
        s.bundles = (bundle(("opaque", "cutout")), bundle(("sky", "blend", "add", "subtract")))
        if self.options["mirror"] and textured and not wire:
            s.mirror = (bundle(("opaque", "cutout"), True), bundle(("sky", "blend", "add", "subtract"), True))

    def _mirror_pass(self, cam, m, eye, g):
        """The scene as seen in the plane of the road under the camera, drawn into the texture the road shader samples by screen position."""
        d, o = self.device, self.options
        plane = world_mirror.road_height(self, eye)
        if plane is None or eye[2] < plane + 0.2:
            return
        mm = world_mirror.mirrored(m, plane)
        mg = g.copy()
        mg[:16] = np.ascontiguousarray(mm.T, np.float32).reshape(-1)
        mg[16:19] = [eye[0], eye[1], 2.0 * plane - eye[2]]
        d.queue.write_buffer(self.globals_buf, 0, mg.tobytes())
        self.frame_id += 1
        shown = [s for s in self.sections.values() if s.drawn and _in_view(mm, s.lo, s.hi)]
        color, depth = self.mirror_target
        enc = d.create_command_encoder()
        rp = enc.begin_render_pass(
            color_attachments=[dict(view=self.mirror_view, clear_value=tuple(c / 255.0 for c in SKY) + (1.0,), load_op="clear", store_op="store")],
            depth_stencil_attachment=dict(view=depth.create_view(), depth_clear_value=1.0, depth_load_op="clear", depth_store_op="store"))
        for i in (0, 1):
            bundles = [s.mirror[i] for s in shown if s.mirror[i] is not None]
            if bundles:
                rp.execute_bundles(bundles)
            self._draw_live(rp, shown, i, self.clock if o["texture_anim"] else 0.0, True)
        self.sprites.draw(rp, world_mirror.MirroredCamera(cam), mm, [s for s in self.sections.values() if s.bundles is not None])
        rp.end()
        d.queue.submit([enc.finish()])
        self.frame_id += 1
        d.queue.write_buffer(self.globals_buf, 0, g.tobytes())

    def _lines(self, mesh):
        """The index buffer that draws a mesh as lines, made when first asked for."""
        if mesh["lines"] is None:
            tri = mesh["indices"].reshape(-1, 3)
            data = np.ascontiguousarray(tri[:, [0, 1, 1, 2, 2, 0]], np.uint32)
            mesh["lines"] = self.device.create_buffer_with_data(data=data.tobytes(), usage=self.wgpu.BufferUsage.INDEX)
        return mesh["lines"]

    def set_view_mode(self, mode):
        if mode != self.view_mode:
            self.view_mode = mode
            for s in self.sections.values():
                s.bundles = None

    def _draw_selected(self, rp, shown):
        if self.selected is None or self.selected[0] == "light":      # the marker layer rings a light
            return
        number, index = self.selected
        s = self.sections.get(number)
        if s is None or s not in shown:
            return
        for row in np.flatnonzero(s.source == index):
            h = world_pick.solid_of(self, s, index)
            mesh = self.meshes.get(h)
            if mesh is None:
                continue
            rp.set_pipeline(self.select)
            rp.set_bind_group(0, self.g_group)
            rp.set_bind_group(1, self.r.default_group[0])
            rp.set_vertex_buffer(0, mesh["vbuf"])
            rp.set_vertex_buffer(1, s.instances)
            rp.set_index_buffer(self._lines(mesh), "uint32")
            rp.draw_indexed(len(mesh["indices"]) * 2, 1, 0, 0, int(row))

    def hidden_movers(self):
        """'' or how many moving instances are not drawn because of their flags, counted by flag and by override group."""
        if self.options["show_hidden"] or not self.anim_bank.by_guid:
            return ""
        moving = np.array(list(self.anim_bank.by_guid), np.uint32)
        total, flags, groups = 0, {}, {}
        for s in self.sections.values():
            d = s.data
            if not len(d.guids):
                continue
            bits = world_data.hidden_bits(d)
            for i in np.flatnonzero(np.isin(d.guids, moving) & (bits != 0)):
                total += 1
                for name in scenery.decode_instance_flags(int(bits[i])):
                    flags[name] = flags.get(name, 0) + 1
                for name in set(g for g, _f in self.group_names.get(tuple(int(v) for v in d.ids[i]), ())) or {"no group"}:
                    groups[name] = groups.get(name, 0) + 1
        if not total:
            return ""

        def counted(c):
            return ", ".join("%s %d" % kv for kv in sorted(c.items(), key=lambda kv: -kv[1])[:6])
        return "%d movers hidden by flags (%s; groups: %s)" % (total, counted(flags), counted(groups))

    # ------------------------------------------------------------------------------------- texture animation
    def _frames_changed(self):
        """The textures of every frame-swap pack: what uses them is drawn live from now on, so the draw lists are made again."""
        self.frame_slots = {}
        for n in sorted(self.tex_anims):
            for a in self.tex_anims[n]:
                for slot, key in enumerate(a.frames):
                    self.frame_slots.setdefault(key, (a, slot))
        for s in self.sections.values():
            s.bundles = None

    def live_count(self):
        return sum(len(s.live[0]) + len(s.live[1]) for s in self.sections.values())

    def _scroll_group(self, effect, key, scroll, t, e):
        """The constants of a texture that scrolls: a copy of the effect's (or the plain shader's) with its own cvTextureOffset."""
        values = texture_anim.scroll_at(scroll, t)
        reg = None
        if e is not None:
            reg = e["info"]["vs"].get("cvTextureOffset")
            if reg is None:
                return e["constants"]
        cache = self.scroll_buffers.get((effect, key))
        usage = self.wgpu.BufferUsage.UNIFORM | self.wgpu.BufferUsage.COPY_DST
        if cache is None:
            if e is not None:
                buf = self.device.create_buffer(size=16 * e["info"]["vs_size"], usage=usage)
                ps = e["buffers"][1]
                group = self.device.create_bind_group(layout=e["c_layout"], entries=[
                    dict(binding=0, resource=dict(buffer=buf, offset=0, size=buf.size)), dict(binding=1, resource=dict(buffer=ps, offset=0, size=ps.size))])
            else:
                buf = self.device.create_buffer(size=128, usage=usage)
                group = self.device.create_bind_group(layout=self.g_layout, entries=[dict(binding=0, resource=dict(buffer=buf, offset=0, size=128))])
            cache = self.scroll_buffers[(effect, key)] = dict(buf=buf, group=group, frame=-1)
        if cache["frame"] != self.frame_id:
            if e is not None:
                data = e["vs_data"].copy()
                data[reg[0] * 4:reg[0] * 4 + 4] = values
            else:
                data = self.globals_data.copy()
                data[28:32] = values
            self.device.queue.write_buffer(cache["buf"], 0, data.tobytes())
            cache["frame"] = self.frame_id
        return cache["group"]

    def _draw_live(self, rp, shown, which, t, mirror=False):
        """The parts that scroll or swap frames, drawn with what the clock says (the draw lists only hold what stands still)."""
        for s in shown:
            if not s.live[which]:
                continue
            rp.set_vertex_buffer(1, s.instances)
            for kind, mesh, i0, ni, first, count, effect, tex_hash, normal in s.live[which]:
                if mirror and effect == ROAD_EFFECT:
                    continue
                slot = self.frame_slots.get(tex_hash)
                shown_hash = slot[0].shown(slot[1], t) if slot is not None else tex_hash
                if shown_hash not in self.textures:
                    shown_hash = tex_hash
                tex = self.textures.get(shown_hash)
                scroll = (tex or {}).get("scroll") or (self.textures.get(tex_hash) or {}).get("scroll")
                e = self.effects.get(effect)
                if e is not None:
                    pipe = e["pipes"][kind]
                    groups = (e["frame"], self._material(effect, shown_hash, normal),
                              e["constants"] if scroll is None else self._scroll_group(effect, shown_hash, scroll, t, e))
                else:
                    pipe = self.builtin[kind]
                    groups = (self.g_group if scroll is None else self._scroll_group(-1, shown_hash, scroll, t, None),
                              tex["group"] if tex else self.r.default_group[0], None)
                rp.set_pipeline(pipe)
                for slot_no, group in enumerate(groups):
                    if group is not None:
                        rp.set_bind_group(slot_no, group)
                rp.set_vertex_buffer(0, mesh["vbuf"])
                rp.set_index_buffer(mesh["ibuf"], "uint32")
                rp.draw_indexed(ni, count, i0, 0, first)

    # ------------------------------------------------------------------------------------- motion
    def _anim_changed(self):
        nodes = [n for number in sorted(self.anim_nodes) for n in self.anim_nodes[number]]
        self.anim_bank = world_anim.WorldAnimBank(nodes)
        self.anim_version += 1

    def _bind_anim(self, s):
        """Which instances of a section move: the ones whose scenery guid a world_anim node names (the nodes are in other sections)."""
        if s.moving_version == self.anim_version:
            return
        s.moving_version = self.anim_version
        s.moving, s.lo, s.hi = [], s.data.lo, s.data.hi
        if s.source is None or not len(s.source) or not self.options["animations"] or not self.anim_bank.by_guid:
            return
        guids = s.data.guids[s.source]
        lo, hi = s.data.lo, s.data.hi
        for row in np.flatnonzero(np.isin(guids, np.array(list(self.anim_bank.by_guid), np.uint32))):
            node = self.anim_bank.by_guid[int(guids[row])]
            rows = node.rows()
            if rows is None:
                continue
            s.moving.append((int(row), node))
            at = rows[:, [3, 7, 11]]
            lo, hi = np.minimum(lo, at.min(axis=0) - MOTION_MARGIN), np.maximum(hi, at.max(axis=0) + MOTION_MARGIN)
        s.lo, s.hi = lo, hi

    def _animate(self, shown):
        """The transforms of the moving instances at this time: a few rows of an instance buffer, the draw lists stay as they are."""
        if not self.options["animations"]:
            return
        for s in shown:
            for row, node in s.moving:
                self.device.queue.write_buffer(s.instances, row * 48, np.ascontiguousarray(node.row_at(self.clock), np.float32).tobytes())

    def moving_count(self):
        return sum(len(s.moving) for s in self.sections.values())

    # ------------------------------------------------------------------------------------- frame
    def render(self, cam, w, h):
        from .gpu import view_proj
        r, d, wg, o = self.r, self.device, self.wgpu, self.options
        w, h = max(int(w), 8), max(int(h), 8)
        r._targets(w, h)
        (_sz, color, depth, row, buf) = r.target
        eye = cam.basis()[0]
        m = view_proj(cam, w, h, near=max(0.3, cam.dist * 0.01), far=30000.0)
        self.frame_id += 1
        self.clock = time.time() - self.started
        g = np.zeros(32, np.float32)
        g[:16] = np.ascontiguousarray(m.T, np.float32).reshape(-1)
        g[16:19] = eye
        g[20:23] = [c / 255.0 for c in SKY]
        g[23] = 1.0 if o["fog"] else 0.0
        g[24], g[25], g[26] = o["power"], o["brightness"], 1.0 / max(o["fog_distance"], 1.0)
        g[27] = 0.0 if o.get("untextured") else 1.0
        self.globals_data = g
        d.queue.write_buffer(self.globals_buf, 0, g.tobytes())
        shown = []
        for n in sorted(self.sections):
            s = self.sections[n]
            if s.bundles is None:
                self._record(s)
            self._bind_anim(s)
            if s.drawn and _in_view(m, s.lo, s.hi):
                shown.append(s)
        self.visible_sections = len(shown)
        self._animate(shown)
        if o["mirror"] and self.view_mode == "textured" and self.mirror_view is not None:
            try:
                self._mirror_pass(cam, m, eye, g)
            except Exception as exc:                # the road mirror is a nicety: without it the road shows the flat stand-in
                o["mirror"] = False
                self.materials.clear()
                for s in self.sections.values():
                    s.bundles = None
                self.shader_notes.append("road mirror off: %s: %s" % (type(exc).__name__, str(exc)[:80]))
        enc = d.create_command_encoder()
        rp = enc.begin_render_pass(
            color_attachments=[dict(view=color.create_view(), clear_value=tuple(c / 255.0 for c in SKY) + (1.0,), load_op="clear", store_op="store")],
            depth_stencil_attachment=dict(view=depth.create_view(), depth_clear_value=1.0, depth_load_op="clear", depth_store_op="store"))
        for i in (0, 1):
            bundles = [s.bundles[i] for s in shown if s.bundles[i] is not None]
            if bundles:
                rp.execute_bundles(bundles)
            self._draw_live(rp, shown, i, self.clock if o["texture_anim"] else 0.0)
        self._draw_selected(rp, shown)
        self.sprites.draw(rp, cam, m, [s for s in self.sections.values() if s.bundles is not None])
        self.overlay.draw(rp, m)
        rp.end()
        enc.copy_texture_to_buffer(dict(texture=color, mip_level=0, origin=(0, 0, 0)), dict(buffer=buf, offset=0, bytes_per_row=row, rows_per_image=h), (w, h, 1))
        d.queue.submit([enc.finish()])
        buf.map_sync(wg.MapMode.READ)
        out = np.frombuffer(buf.read_mapped(), np.uint8).reshape(h, row)[:, :w * 4].reshape(h, w, 4)[:, :, :3].copy()
        buf.unmap()
        return out


def _in_view(m, lo, hi):
    """False when the box lo..hi lies entirely outside one side of the view (clip = m @ point)."""
    if lo is None:
        return True
    pts = np.array([[x, y, z, 1.0] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    c = pts @ m.T
    x, y, z, w = c[:, 0], c[:, 1], c[:, 2], c[:, 3]
    return not ((x < -w).all() or (x > w).all() or (y < -w).all() or (y > w).all() or (z < 0).all() or (z > w).all())
