"""Overlays on the streamed world: named layers of coloured line segments and, optionally, translucent triangles (lane view,
collision walls) that the viewer builds and sends. Drawn after the scenery and the effect layer, depth tested against the scenery, a little toward the camera so a
line lying on a road does not flicker. The render process only draws; what the lines mean is decided where they are built."""
import numpy as np

LINE = np.dtype([("pos", "<f4", 3), ("col", "<f4", 4)])         # 28 bytes, two vertices per line

SHADER = """
struct View { view_proj : mat4x4<f32> };
@group(0) @binding(0) var<uniform> v : View;
struct VOut { @builtin(position) pos : vec4<f32>, @location(0) colour : vec4<f32> };

@vertex
fn vs(@location(0) p : vec3<f32>, @location(1) c : vec4<f32>) -> VOut {
    var q = v.view_proj * vec4<f32>(p, 1.0);
    q.z = q.z - 0.0004 * q.w;
    var o : VOut;
    o.pos = q;
    o.colour = c;
    return o;
}

@fragment
fn fs(i : VOut) -> @location(0) vec4<f32> {
    return i.colour;
}
"""


def pack(pos, col):
    """Vertex array of a layer from (n, 3) positions and (n, 4) colours; n is even (two vertices per line)."""
    out = np.zeros(len(pos), LINE)
    out["pos"], out["col"] = pos, col
    return out


class Overlay(object):
    def __init__(self, world):
        w = self.wgpu = world.wgpu
        self.world, d = world, world.device
        module = d.create_shader_module(code=SHADER)
        self.view_buf = d.create_buffer(size=64, usage=w.BufferUsage.UNIFORM | w.BufferUsage.COPY_DST)
        layout = d.create_bind_group_layout(entries=[dict(binding=0, visibility=w.ShaderStage.VERTEX, buffer=dict(type="uniform"))])
        self.group = d.create_bind_group(layout=layout, entries=[dict(binding=0, resource=dict(buffer=self.view_buf, offset=0, size=64))])
        attrs = [dict(format="float32x3", offset=0, shader_location=0), dict(format="float32x4", offset=12, shader_location=1)]
        blend = dict(color=dict(src_factor="src-alpha", dst_factor="one-minus-src-alpha", operation="add"),
                     alpha=dict(src_factor="one", dst_factor="one-minus-src-alpha", operation="add"))
        pl = d.create_pipeline_layout(bind_group_layouts=[layout])
        self.pipelines = {}
        for topology in ("line-list", "triangle-list"):
            self.pipelines[topology] = d.create_render_pipeline(
                layout=pl,
                vertex=dict(module=module, entry_point="vs", buffers=[dict(array_stride=LINE.itemsize, step_mode="vertex", attributes=attrs)]),
                primitive=dict(topology=topology, cull_mode="none"),
                depth_stencil=dict(format="depth32float", depth_write_enabled=False, depth_compare="less-equal"),
                multisample=dict(count=1), fragment=dict(module=module, entry_point="fs", targets=[dict(format="rgba8unorm", blend=blend)]))
        self.layers = {}            # name -> dict(lines=(buffer, vertex count) or None, fill=(buffer, vertex count) or None)

    def _buffer(self, data):
        if data is None or not len(data):
            return None
        data = np.ascontiguousarray(data, LINE)
        return (self.world.device.create_buffer_with_data(data=data.tobytes(), usage=self.wgpu.BufferUsage.VERTEX), len(data))

    def set(self, name, data):
        """Replace (or with None, remove) a layer. data is a LINE array (two vertices per line) or (lines, triangles), the triangles
        a LINE array of three vertices each; either may be empty."""
        self.layers.pop(name, None)
        if data is None:
            return
        lines, tris = data if isinstance(data, tuple) else (data, None)
        layer = dict(lines=self._buffer(lines), fill=self._buffer(tris))
        if layer["lines"] or layer["fill"]:
            self.layers[name] = layer

    def counts(self):
        """Lines per layer (a layer that only has a fill counts its triangles)."""
        return dict((name, (l["lines"][1] // 2) if l["lines"] else l["fill"][1] // 3) for name, l in self.layers.items())

    def draw(self, rp, view_proj):
        if not self.layers:
            return
        self.world.device.queue.write_buffer(self.view_buf, 0, np.ascontiguousarray(view_proj.T, np.float32).tobytes())
        rp.set_bind_group(0, self.group)
        for key, topology in (("fill", "triangle-list"), ("lines", "line-list")):         # the fill first: the lines stay readable on it
            rp.set_pipeline(self.pipelines[topology])
            for layer in self.layers.values():
                if layer[key]:
                    rp.set_vertex_buffer(0, layer[key][0])
                    rp.draw(layer[key][1])
