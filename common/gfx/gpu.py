"""GPU renderer on wgpu (Vulkan on Windows and Linux, Metal on macOS): the same picture as the software renderer, per pixel textures,
smooth or flat two-sided light, depth buffer, drawn offscreen and read back as pixels.

    r = GpuRenderer()                      # raises RuntimeError when there is no adapter
    r.set_scene(positions, normals, uvs, triangles, tri_mat, textures)   # numpy arrays; textures are RGBA uint8 (h, w, 4)
    pixels = r.render(camera, w, h, mode, shading)                      # (h, w, 3) uint8

The scene is sorted by material so that one draw call covers all the triangles of one texture. Textures live on the GPU in a cache
keyed by the caller's texture ids.
"""
import math

import numpy as np

from . import software

SHADER = """
struct Globals {
    view_proj : mat4x4<f32>,
    forward : vec4<f32>,
    flags : vec4<f32>,      // x smooth (1) or flat (0), y textured (1) or solid, z alpha cutoff
};
@group(0) @binding(0) var<uniform> g : Globals;
@group(1) @binding(0) var tex : texture_2d<f32>;
@group(1) @binding(1) var samp : sampler;

struct VOut {
    @builtin(position) pos : vec4<f32>,
    @location(0) wpos : vec3<f32>,
    @location(1) normal : vec3<f32>,
    @location(2) uv : vec2<f32>,
};

@group(2) @binding(0) var<storage, read> palette : array<mat4x4<f32>>;

@vertex
fn vs_skin(@location(0) p : vec3<f32>, @location(1) n : vec3<f32>, @location(2) uv : vec2<f32>,
           @location(3) w : vec3<f32>, @location(4) b : vec3<u32>) -> VOut {
    var pos = p;
    var nor = n;
    if (w.x + w.y + w.z > 0.001) {
        let p4 = vec4<f32>(p, 1.0);
        let n4 = vec4<f32>(n, 0.0);
        pos = (palette[b.x] * p4).xyz * w.x + (palette[b.y] * p4).xyz * w.y + (palette[b.z] * p4).xyz * w.z;
        nor = (palette[b.x] * n4).xyz * w.x + (palette[b.y] * n4).xyz * w.y + (palette[b.z] * n4).xyz * w.z;
    }
    var o : VOut;
    o.pos = g.view_proj * vec4<f32>(pos, 1.0);
    o.wpos = pos;
    o.normal = nor;
    o.uv = uv;
    return o;
}

@vertex
fn vs(@location(0) p : vec3<f32>, @location(1) n : vec3<f32>, @location(2) uv : vec2<f32>) -> VOut {
    var o : VOut;
    o.pos = g.view_proj * vec4<f32>(p, 1.0);
    o.wpos = p;
    o.normal = n;
    o.uv = uv;
    return o;
}

@fragment
fn fs(i : VOut) -> @location(0) vec4<f32> {
    var n = normalize(i.normal);
    if (g.flags.x < 0.5) {
        n = normalize(cross(dpdx(i.wpos), dpdy(i.wpos)));
    }
    let light = 0.35 + 0.65 * abs(dot(n, g.forward.xyz));
    var c = vec3<f32>(170.0 / 255.0);
    if (g.flags.y > 0.5) {
        let t = textureSample(tex, samp, i.uv);
        if (t.a < g.flags.z) {
            discard;
        }
        c = t.rgb;
    }
    return vec4<f32>(c * light, 1.0);
}

@fragment
fn fs_wire(i : VOut) -> @location(0) vec4<f32> {
    return vec4<f32>(190.0 / 255.0, 200.0 / 255.0, 215.0 / 255.0, 1.0);
}
"""


def view_proj(cam, w, h, near=None, far=None):
    """Row-major 4x4 (clip = M @ [x y z 1]) for a camera: right-handed view, WebGPU depth range 0..1."""
    eye, f, right, up = cam.basis()
    view = np.eye(4)
    view[0, :3], view[1, :3], view[2, :3] = right, up, -f
    view[:3, 3] = -view[:3, :3] @ eye
    near = near or max(cam.dist * 0.003, 0.002)
    far = far or cam.dist * 400.0
    t = 1.0 / math.tan(cam.fov / 2.0)
    proj = np.zeros((4, 4))
    proj[0, 0], proj[1, 1] = t / (w / float(h)), t
    proj[2, 2], proj[2, 3] = far / (near - far), near * far / (near - far)
    proj[3, 2] = -1.0
    return proj @ view


TYPE_RANK = {"DiscreteGPU": 0, "IntegratedGPU": 1, "VirtualGPU": 2, "CPU": 3}
BACKEND_RANK = {"Vulkan": 0, "Metal": 0, "D3D12": 1, "D3D11": 2, "OpenGL": 3}
TYPE_WORDS = {"DiscreteGPU": "discrete", "IntegratedGPU": "integrated", "VirtualGPU": "virtual", "CPU": "software"}


class DeviceNotFound(RuntimeError):
    pass


def adapter_key(info):
    return "%s|%s" % (info.get("device", "?"), info.get("backend_type", "?"))


def adapter_label(info):
    return "%s (%s, %s)" % (info.get("device", "?"), info.get("backend_type", "?"), TYPE_WORDS.get(info.get("adapter_type"), info.get("adapter_type", "?")))


def list_adapters():
    """[{key, label, name, backend, type}] of every graphics device wgpu can use, best first (real GPUs before software, Vulkan first)."""
    import wgpu
    out = []
    for a in wgpu.gpu.enumerate_adapters_sync():
        i = dict(a.info)
        out.append(dict(key=adapter_key(i), label=adapter_label(i), name=i.get("device", "?"), backend=i.get("backend_type", "?"),
                        type=i.get("adapter_type", "?")))
    out.sort(key=lambda d: (TYPE_RANK.get(d["type"], 9), BACKEND_RANK.get(d["backend"], 9)))
    return out


class GpuRenderer(object):
    def __init__(self, power="high-performance", device=""):
        """device: an adapter key from list_adapters() ('' = the best one: a discrete GPU, else an integrated one, Vulkan first)."""
        import wgpu
        self.wgpu = wgpu
        adapter = None
        try:
            adapters = list(wgpu.gpu.enumerate_adapters_sync())
        except Exception:
            adapters = []
        if device:
            adapter = next((a for a in adapters if adapter_key(dict(a.info)) == device), None)
            if adapter is None:
                raise DeviceNotFound("graphics device %r not found" % device)
        elif adapters:
            adapter = min(adapters, key=lambda a: (TYPE_RANK.get(a.info.get("adapter_type"), 9), BACKEND_RANK.get(a.info.get("backend_type"), 9)))
        else:
            adapter = wgpu.gpu.request_adapter_sync(power_preference=power)
        if adapter is None:
            raise RuntimeError("no GPU adapter")
        self.adapter = adapter
        info = adapter.info
        self.name = "%s (%s)" % (info.get("device", "?"), info.get("backend_type", "?"))
        self.is_software = info.get("adapter_type") == "CPU"
        features = ["texture-compression-bc"] if "texture-compression-bc" in adapter.features else []   # DXT textures as stored
        self.device = adapter.request_device_sync(required_features=features)
        d = self.device
        self.module = d.create_shader_module(code=SHADER)
        self.globals_buf = d.create_buffer(size=96, usage=wgpu.BufferUsage.UNIFORM | wgpu.BufferUsage.COPY_DST)
        self.g_layout = d.create_bind_group_layout(entries=[dict(binding=0, visibility=wgpu.ShaderStage.VERTEX | wgpu.ShaderStage.FRAGMENT,
                                                                 buffer=dict(type="uniform"))])
        self.t_layout = d.create_bind_group_layout(entries=[
            dict(binding=0, visibility=wgpu.ShaderStage.FRAGMENT, texture=dict(sample_type="float", view_dimension="2d")),
            dict(binding=1, visibility=wgpu.ShaderStage.FRAGMENT, sampler=dict(type="filtering"))])
        self.g_group = d.create_bind_group(layout=self.g_layout, entries=[dict(binding=0, resource=dict(buffer=self.globals_buf, offset=0, size=96))])
        self.p_layout = d.create_bind_group_layout(entries=[dict(binding=0, visibility=wgpu.ShaderStage.VERTEX, buffer=dict(type="read-only-storage"))])
        self.layout = d.create_pipeline_layout(bind_group_layouts=[self.g_layout, self.t_layout])
        self.layout_skin = d.create_pipeline_layout(bind_group_layouts=[self.g_layout, self.t_layout, self.p_layout])
        self.sampler = d.create_sampler(address_mode_u="repeat", address_mode_v="repeat", mag_filter="linear", min_filter="linear",
                                        mipmap_filter="linear")
        vbl = [dict(array_stride=12, attributes=[dict(format="float32x3", offset=0, shader_location=0)]),
               dict(array_stride=12, attributes=[dict(format="float32x3", offset=0, shader_location=1)]),
               dict(array_stride=8, attributes=[dict(format="float32x2", offset=0, shader_location=2)])]
        self._vbl = vbl
        self._vbl_skin = vbl + [dict(array_stride=12, attributes=[dict(format="float32x3", offset=0, shader_location=3)]),
                                dict(array_stride=12, attributes=[dict(format="uint32x3", offset=0, shader_location=4)])]
        self.pipelines = {}
        self.tex_cache = {}                       # texture id -> (bind group, bytes)
        self.tex_bytes = 0
        self.tex_budget = 1536 * 1024 * 1024
        self.scene = None
        self.target = None
        self.depth = None
        self.readback = None
        self.default_group = self._texture_group(np.full((1, 1, 4), (160, 160, 160, 255), np.uint8), None)

    # ----------------------------------------------------------------------------------------- pipelines and textures
    def _pipeline(self, kind, skinned=False):
        key = (kind, skinned)
        if key in self.pipelines:
            return self.pipelines[key]
        wire = kind == "wire"
        p = self.device.create_render_pipeline(
            layout=self.layout_skin if skinned else self.layout,
            vertex=dict(module=self.module, entry_point="vs_skin" if skinned else "vs", buffers=self._vbl_skin if skinned else self._vbl),
            primitive=dict(topology="line-list" if wire else "triangle-list", cull_mode="none"),
            depth_stencil=dict(format="depth32float", depth_write_enabled=True, depth_compare="less-equal"),
            multisample=dict(count=1),
            fragment=dict(module=self.module, entry_point="fs_wire" if wire else "fs",
                          targets=[dict(format="rgba8unorm")]))
        self.pipelines[key] = p
        return p

    def _texture_group(self, rgba, tid):
        """Upload an RGBA array (h, w, 4) with its mip levels and make the bind group for it."""
        w = self.wgpu
        rgba = np.ascontiguousarray(rgba)
        h, wd = rgba.shape[:2]
        levels = max(1, int(math.floor(math.log2(max(h, wd)))) + 1)
        tex = self.device.create_texture(size=(wd, h, 1), mip_level_count=levels, format="rgba8unorm",
                                         usage=w.TextureUsage.TEXTURE_BINDING | w.TextureUsage.COPY_DST)
        level, cur = 0, rgba
        total = 0
        while True:
            ch, cw = cur.shape[:2]
            self.device.queue.write_texture(dict(texture=tex, mip_level=level, origin=(0, 0, 0)), cur.tobytes(),
                                            dict(offset=0, bytes_per_row=cw * 4, rows_per_image=ch), (cw, ch, 1))
            total += cur.nbytes
            if level + 1 >= levels:
                break
            cur = _box_down(cur)
            level += 1
        grp = self.device.create_bind_group(layout=self.t_layout, entries=[dict(binding=0, resource=tex.create_view()),
                                                                          dict(binding=1, resource=self.sampler)])
        return grp, total

    def _ensure_texture(self, tid, arr):
        if tid in self.tex_cache:
            self.tex_cache[tid] = self.tex_cache.pop(tid)       # most recently used last
            return self.tex_cache[tid][0]
        if not isinstance(arr, np.ndarray):
            return self.default_group[0]                         # the caller thought we had it and we do not
        grp, nb = self._texture_group(arr, tid)
        self.tex_cache[tid] = (grp, nb)
        self.tex_bytes += nb
        while self.tex_bytes > self.tex_budget and len(self.tex_cache) > 1:
            k = next(iter(self.tex_cache))
            self.tex_bytes -= self.tex_cache.pop(k)[1]
        return grp

    # ----------------------------------------------------------------------------------------- scene
    def set_scene(self, positions, normals, uvs, triangles, tri_mat, textures, tex_ids=None, skin=None):
        """textures: list of RGBA arrays or None; tex_ids: the caller's ids for them (so a texture is uploaded once).
        skin: (weights (n,3) float, bones (n,3) int) when the vertices are moved by a palette of matrices (update_palette).
        Returns the scene (render(scene=...) draws it); the last one set is also self.scene."""
        d, w = self.device, self.wgpu
        tris = np.asarray(triangles, np.uint32).reshape(-1, 3)
        mat = np.asarray(tri_mat, np.int64) if tri_mat is not None else np.full(len(tris), -1, np.int64)
        order = np.argsort(mat, kind="stable")
        tris, mat = tris[order], mat[order]
        # one draw per material: runs of equal values in the sorted array
        cuts = np.nonzero(np.diff(mat))[0] + 1 if len(mat) else np.array([], np.int64)
        starts = np.concatenate([[0], cuts]) if len(mat) else np.array([], np.int64)
        ends = np.concatenate([cuts, [len(mat)]]) if len(mat) else np.array([], np.int64)
        draws = []
        for s_, e_ in zip(starts, ends):
            m = int(mat[s_])
            tex = textures[m] if 0 <= m < len(textures) else None
            if tex is None:
                grp = self.default_group[0]
            else:
                tid = tex_ids[m] if tex_ids is not None else id(tex)
                grp = self._ensure_texture(tid, tex)       # tex may be a marker for "already on the GPU"
            draws.append((grp, int(s_) * 3, int(e_ - s_) * 3))
        pos = np.ascontiguousarray(positions, np.float32)
        nrm = np.ascontiguousarray(normals, np.float32) if normals is not None else np.zeros_like(pos)
        uv = np.ascontiguousarray(uvs, np.float32) if uvs is not None else np.zeros((len(pos), 2), np.float32)
        usage_v = w.BufferUsage.VERTEX | w.BufferUsage.COPY_DST
        scene = self.scene = dict(
            n=len(pos), draws=draws, tri_count=len(tris), skin=None,
            pos=d.create_buffer_with_data(data=pos.tobytes() or b"\0" * 12, usage=usage_v),
            nrm=d.create_buffer_with_data(data=nrm.tobytes() or b"\0" * 12, usage=usage_v),
            uv=d.create_buffer_with_data(data=uv.tobytes() or b"\0" * 8, usage=usage_v),
            idx=d.create_buffer_with_data(data=tris.tobytes() or b"\0" * 12, usage=w.BufferUsage.INDEX | w.BufferUsage.COPY_DST),
            edges=None, tris=tris)
        if skin is not None:
            wts, bones = skin
            scene["skin"] = dict(
                w=d.create_buffer_with_data(data=np.ascontiguousarray(wts, np.float32).tobytes() or b"\0" * 12, usage=usage_v),
                b=d.create_buffer_with_data(data=np.ascontiguousarray(bones, np.uint32).tobytes() or b"\0" * 12, usage=usage_v),
                palette=None, cap=0, group=None)
            self.update_palette(np.tile(np.eye(4, dtype=np.float32), (1, 1, 1)), scene)
        return scene

    def update_vertices(self, positions, normals=None, scene=None):
        """Move the vertices of a scene (an animation frame)."""
        scene = scene or self.scene
        if scene is None:
            return
        q = self.device.queue
        q.write_buffer(scene["pos"], 0, np.ascontiguousarray(positions, np.float32).tobytes())
        if normals is not None:
            q.write_buffer(scene["nrm"], 0, np.ascontiguousarray(normals, np.float32).tobytes())

    def update_palette(self, matrices, scene=None):
        """A pose of a skinned scene: matrices (k, 4, 4), row-vector convention (p @ M), one per bone the vertices name."""
        scene = scene or self.scene
        if scene is None or scene.get("skin") is None:
            return
        sk = scene["skin"]
        m = np.ascontiguousarray(matrices, np.float32).reshape(-1, 4, 4)
        if sk["palette"] is None or len(m) > sk["cap"]:
            sk["cap"] = max(len(m), 16)
            sk["palette"] = self.device.create_buffer(size=64 * sk["cap"], usage=self.wgpu.BufferUsage.STORAGE | self.wgpu.BufferUsage.COPY_DST)
            sk["group"] = self.device.create_bind_group(layout=self.p_layout, entries=[dict(binding=0, resource=dict(buffer=sk["palette"], offset=0, size=64 * sk["cap"]))])
        self.device.queue.write_buffer(sk["palette"], 0, m.tobytes())

    def _edges(self, sc):
        if sc["edges"] is None:
            t = sc["tris"]
            e = np.stack([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]], axis=1).reshape(-1, 2)
            sc["edges"] = self.device.create_buffer_with_data(data=e.astype(np.uint32).tobytes() or b"\0" * 8,
                                                              usage=self.wgpu.BufferUsage.INDEX | self.wgpu.BufferUsage.COPY_DST)
            sc["edge_count"] = len(e) * 2
        return sc["edges"], sc["edge_count"]

    # ----------------------------------------------------------------------------------------- frame
    def _targets(self, w, h):
        if self.target is not None and self.target[0] == (w, h):
            return
        d, wg = self.device, self.wgpu
        color = d.create_texture(size=(w, h, 1), format="rgba8unorm", usage=wg.TextureUsage.RENDER_ATTACHMENT | wg.TextureUsage.COPY_SRC)
        depth = d.create_texture(size=(w, h, 1), format="depth32float", usage=wg.TextureUsage.RENDER_ATTACHMENT)
        row = (w * 4 + 255) // 256 * 256
        buf = d.create_buffer(size=row * h, usage=wg.BufferUsage.COPY_DST | wg.BufferUsage.MAP_READ)
        self.target = ((w, h), color, depth, row, buf)

    def render(self, cam, w, h, mode="textured", shading="smooth", background=(48, 48, 52), scene=None):
        """(h, w, 3) uint8 pixels. mode: 'textured', 'flat' (untextured grey) or 'wire'."""
        w, h = max(int(w), 8), max(int(h), 8)
        self._targets(w, h)
        (_sz, color, depth, row, buf) = self.target
        d, wg = self.device, self.wgpu
        _eye, fwd, _r, _u = cam.basis()
        g = np.zeros(24, np.float32)
        g[:16] = np.ascontiguousarray(view_proj(cam, w, h).T, np.float32).reshape(-1)
        g[16:19] = fwd
        g[20], g[21], g[22] = (1.0 if shading == "smooth" else 0.0), (1.0 if mode == "textured" else 0.0), 100.0 / 255.0
        d.queue.write_buffer(self.globals_buf, 0, g.tobytes())
        enc = d.create_command_encoder()
        bg = [c / 255.0 for c in background]
        rp = enc.begin_render_pass(
            color_attachments=[dict(view=color.create_view(), clear_value=(bg[0], bg[1], bg[2], 1.0), load_op="clear", store_op="store")],
            depth_stencil_attachment=dict(view=depth.create_view(), depth_clear_value=1.0, depth_load_op="clear", depth_store_op="store"))
        sc = scene if scene is not None else self.scene
        if sc is not None and sc["tri_count"]:
            sk = sc.get("skin")
            rp.set_pipeline(self._pipeline("wire" if mode == "wire" else "tri", sk is not None))
            rp.set_bind_group(0, self.g_group)
            rp.set_vertex_buffer(0, sc["pos"])
            rp.set_vertex_buffer(1, sc["nrm"])
            rp.set_vertex_buffer(2, sc["uv"])
            if sk is not None:
                rp.set_vertex_buffer(3, sk["w"])
                rp.set_vertex_buffer(4, sk["b"])
                rp.set_bind_group(2, sk["group"])
            if mode == "wire":
                ebuf, ecount = self._edges(sc)
                rp.set_bind_group(1, self.default_group[0])
                rp.set_index_buffer(ebuf, "uint32")
                rp.draw_indexed(ecount, 1, 0, 0, 0)
            else:
                rp.set_index_buffer(sc["idx"], "uint32")
                for grp, first, count in sc["draws"]:
                    rp.set_bind_group(1, grp)
                    rp.draw_indexed(count, 1, first, 0, 0)
        rp.end()
        enc.copy_texture_to_buffer(dict(texture=color, mip_level=0, origin=(0, 0, 0)), dict(buffer=buf, offset=0, bytes_per_row=row, rows_per_image=h), (w, h, 1))
        d.queue.submit([enc.finish()])
        buf.map_sync(wg.MapMode.READ)
        raw = np.frombuffer(buf.read_mapped(), np.uint8).reshape(h, row)[:, :w * 4].reshape(h, w, 4)
        out = raw[:, :, :3].copy()
        buf.unmap()
        return out


def _box_down(a):
    """Half size by averaging 2x2 texels (mip levels)."""
    h, w = a.shape[:2]
    h2, w2 = max(h // 2, 1), max(w // 2, 1)
    a = a[:h2 * 2 if h > 1 else 1, :w2 * 2 if w > 1 else 1].astype(np.uint16)
    if h > 1 and w > 1:
        s = a[0::2, 0::2] + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2]
        return (s // 4).astype(np.uint8)
    if h > 1:
        return ((a[0::2] + a[1::2]) // 2).astype(np.uint8)
    return ((a[:, 0::2] + a[:, 1::2]) // 2).astype(np.uint8)
