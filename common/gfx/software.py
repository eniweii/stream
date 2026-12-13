"""A small software renderer for model previews: orbit camera, two-sided Lambert shading, painter's algorithm with PIL.
No GPU and no OpenGL: it draws triangles back to front into an image, fast enough for a car (tens of thousands of triangles)
to turn under the mouse. Game space is Z up, X forward, Y left (Ternary scene.js).

    mesh = Mesh(positions, triangles, colors)       # numpy arrays: (n,3) float, (m,3) int, (m,3) uint8 or None
    cam = Camera(); cam.frame(mesh)                  # look at the whole mesh
    img = render(mesh, cam, 640, 480, mode="textured")   # PIL image; mode "textured", "flat" or "wire"
"""
import math

import numpy as np

MAX_TRIANGLES = 150000


class Mesh(object):
    """positions (n,3), triangles (m,3), colors (m,3) a colour per triangle (the fast preview and the flat look).
    Optional, for the per-pixel render: normals (n,3), uvs (n,2), tri_mat (m,) index into textures, textures [RGBA array or None]."""
    def __init__(self, positions, triangles, colors=None, normals=None, uvs=None, tri_mat=None, textures=None, tex_keys=None):
        self.positions = np.asarray(positions, np.float32).reshape(-1, 3)
        self.triangles = np.asarray(triangles, np.int64).reshape(-1, 3)
        self.colors = None if colors is None else np.asarray(colors, np.uint8).reshape(-1, 3)
        self.normals = None if normals is None else np.asarray(normals, np.float32).reshape(-1, 3)
        self.uvs = None if uvs is None else np.asarray(uvs, np.float32).reshape(-1, 2)
        self.tri_mat = None if tri_mat is None else np.asarray(tri_mat, np.int64)
        self.textures = textures or []
        self.tex_keys = tex_keys                  # optional ids (texture hashes) of the textures: lets the render engine send each once

    def vertex_normals(self):
        """The mesh's own normals where it has them, else normals averaged from the faces around each vertex (area weighted)."""
        if getattr(self, "_vn", None) is not None:
            return self._vn
        n = np.zeros((len(self.positions), 3), np.float64)
        if len(self.triangles):
            p = self.positions.astype(np.float64)
            t = self.triangles
            fn = np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]])
            for k in range(3):
                np.add.at(n, t[:, k], fn)
        ln = np.linalg.norm(n, axis=1)
        n[ln > 1e-12] /= ln[ln > 1e-12, None]
        if self.normals is not None and len(self.normals) == len(n):
            have = np.linalg.norm(self.normals, axis=1) > 0.5
            n[have] = self.normals[have]
        self._vn = n.astype(np.float32)
        return self._vn

    def bounds(self):
        if not len(self.positions):
            return np.zeros(3), np.ones(3)
        used = self.positions[np.unique(self.triangles)] if len(self.triangles) else self.positions
        return used.min(axis=0), used.max(axis=0)


class Camera(object):
    def __init__(self):
        self.yaw, self.pitch = math.radians(-35), math.radians(18)
        self.dist = 5.0
        self.target = np.zeros(3)
        self.fov = math.radians(35)

    def frame(self, mesh):
        lo, hi = mesh.bounds()
        self.target = (lo + hi) / 2.0
        radius = max(float(np.linalg.norm(hi - lo)) / 2.0, 0.05)
        self.dist = radius / math.sin(self.fov / 2.0) * 1.05

    def orbit(self, dyaw, dpitch):
        self.yaw += dyaw
        self.pitch = max(-math.pi / 2 + 0.02, min(math.pi / 2 - 0.02, self.pitch + dpitch))

    def zoom(self, factor):
        self.dist = max(0.01, self.dist * factor)

    def basis(self):
        """eye, forward, right, up (unit vectors)."""
        cp = math.cos(self.pitch)
        eye = self.target + self.dist * np.array([cp * math.cos(self.yaw), cp * math.sin(self.yaw), math.sin(self.pitch)])
        f = self.target - eye
        f = f / np.linalg.norm(f)
        right = np.cross(f, [0.0, 0.0, 1.0])
        right = right / np.linalg.norm(right)
        up = np.cross(right, f)
        return eye, f, right, up

    def pan(self, dx, dy, height_px):
        _, _, right, up = self.basis()
        scale = 2.0 * self.dist * math.tan(self.fov / 2.0) / max(height_px, 1)
        self.target = self.target - right * dx * scale + up * dy * scale


def project(points, cam, w, h):
    """(screen xy (n,2), depth (n,)) of points, depth along the view direction."""
    eye, f, right, up = cam.basis()
    rel = points.astype(np.float64) - eye
    z = rel @ f
    focal = (h / 2.0) / math.tan(cam.fov / 2.0)
    zs = np.where(z > 1e-4, z, 1e-4)
    x = w / 2.0 + (rel @ right) / zs * focal
    y = h / 2.0 - (rel @ up) / zs * focal
    return np.stack([x, y], axis=1), z


def render(mesh, cam, w, h, mode="textured", background=(48, 48, 52), shading="flat", fast=False):
    """mode 'textured' | 'flat' (grey) | 'wire'; shading 'flat' (a face's own normal) | 'smooth' (normals blended across faces).
    fast=True draws a colour per triangle (painter's algorithm, instant); otherwise, when the mesh has uvs, every pixel gets its own
    texture colour and normal."""
    if mode != "wire" and mesh.uvs is not None and len(mesh.triangles):
        if not fast:
            return raster(mesh, cam, w, h, mode, shading, background)
        if len(mesh.triangles) > 20000 and w >= 64 and h >= 64:
            # many triangles: the per-pixel renderer at half size is quicker than a polygon call for each triangle
            from PIL import Image
            small = raster(mesh, cam, w // 2, h // 2, mode, shading, background)       # smooth stays smooth while moving
            return small.resize((w, h), Image.NEAREST)
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (max(w, 1), max(h, 1)), background)
    tris = mesh.triangles
    if not len(tris):
        return img
    if len(tris) > MAX_TRIANGLES:
        tris = tris[::int(math.ceil(len(tris) / MAX_TRIANGLES))]
        colors = None if mesh.colors is None else mesh.colors[::int(math.ceil(len(mesh.triangles) / MAX_TRIANGLES))]
    else:
        colors = mesh.colors
    scr, depth = project(mesh.positions, cam, w, h)
    p0, p1, p2 = (mesh.positions[tris[:, i]].astype(np.float64) for i in range(3))
    n = np.cross(p1 - p0, p2 - p0)
    ln = np.linalg.norm(n, axis=1)
    ok = ln > 1e-12
    n[ok] /= ln[ok, None]
    _, f, _, _ = cam.basis()
    if shading == "smooth":
        vn = mesh.vertex_normals().astype(np.float64)
        n = vn[tris].mean(axis=1)
    lambert = 0.35 + 0.65 * np.abs(n @ f)
    d = depth[tris]
    visible = (d.min(axis=1) > 1e-3) & ok
    cx, cy = scr[tris, 0], scr[tris, 1]
    visible &= (cx.max(axis=1) >= 0) & (cx.min(axis=1) <= w) & (cy.max(axis=1) >= 0) & (cy.min(axis=1) <= h)
    idx = np.nonzero(visible)[0]
    idx = idx[np.argsort(-d[idx].mean(axis=1))]
    draw = ImageDraw.Draw(img)
    if mode == "wire":
        for i in idx:
            a, b, c = (tuple(scr[tris[i, k]]) for k in range(3))
            draw.polygon([a, b, c], outline=(190, 200, 215))
        return img
    base = np.full((len(tris), 3), 170, np.float64) if (mode == "flat" or colors is None) else colors.astype(np.float64)
    shaded = np.clip(base * lambert[:, None], 0, 255).astype(np.uint8)
    for i in idx:
        draw.polygon([tuple(scr[tris[i, 0]]), tuple(scr[tris[i, 1]]), tuple(scr[tris[i, 2]])], fill=tuple(int(v) for v in shaded[i]))
    return img


def raster(mesh, cam, w, h, mode, shading, background, batch=1500000):
    """Per-pixel render: triangles back to front, every covered pixel gets its interpolated (perspective-correct) uv and normal,
    the texture's colour there and a two-sided light. Whatever is drawn later wins a pixel, which is the painter's algorithm."""
    from PIL import Image
    tris = mesh.triangles
    scr, depth = project(mesh.positions, cam, w, h)
    d = depth[tris]
    sx, sy = scr[tris, 0], scr[tris, 1]
    p = mesh.positions.astype(np.float64)
    fn = np.cross(p[tris[:, 1]] - p[tris[:, 0]], p[tris[:, 2]] - p[tris[:, 0]])
    ln = np.linalg.norm(fn, axis=1)
    ok = (ln > 1e-12) & (d.min(axis=1) > 1e-3)
    ok &= (sx.max(axis=1) >= 0) & (sx.min(axis=1) < w) & (sy.max(axis=1) >= 0) & (sy.min(axis=1) < h)
    idx = np.nonzero(ok)[0]
    idx = idx[np.argsort(-d[idx].mean(axis=1))]
    fnu = fn / np.where(ln > 1e-12, ln, 1.0)[:, None]
    vn = mesh.vertex_normals().astype(np.float64) if shading == "smooth" else None
    _, f, _, _ = cam.basis()
    buf = np.empty((h, w, 3), np.uint8)
    buf[:] = background
    x0 = np.clip(np.floor(sx[idx].min(axis=1)), 0, w - 1).astype(np.int64)
    x1 = np.clip(np.ceil(sx[idx].max(axis=1)), 0, w - 1).astype(np.int64)
    y0 = np.clip(np.floor(sy[idx].min(axis=1)), 0, h - 1).astype(np.int64)
    y1 = np.clip(np.ceil(sy[idx].max(axis=1)), 0, h - 1).astype(np.int64)
    bw, bh = x1 - x0 + 1, y1 - y0 + 1
    count = bw * bh
    cum = np.cumsum(count)
    start = 0
    textured = mode == "textured"
    while start < len(idx):
        base = cum[start - 1] if start else 0
        stop = int(np.searchsorted(cum, base + batch, side="right"))
        stop = max(stop, start + 1)
        sl = slice(start, stop)
        t = idx[sl]
        cnt = count[sl]
        total = int(cnt.sum())
        rep = np.repeat(np.arange(len(t)), cnt)
        off = np.arange(total) - np.repeat(np.cumsum(cnt) - cnt, cnt)
        ox, oy = off % bw[sl][rep], off // bw[sl][rep]
        px, py = x0[sl][rep] + ox, y0[sl][rep] + oy
        ti = t[rep]
        ax, ay = sx[ti, 0], sy[ti, 0]
        bx, by = sx[ti, 1], sy[ti, 1]
        cx_, cy_ = sx[ti, 2], sy[ti, 2]
        den = (by - cy_) * (ax - cx_) + (cx_ - bx) * (ay - cy_)
        good = np.abs(den) > 1e-9
        qx, qy = px + 0.5, py + 0.5
        l0 = ((by - cy_) * (qx - cx_) + (cx_ - bx) * (qy - cy_)) / np.where(good, den, 1.0)
        l1 = ((cy_ - ay) * (qx - cx_) + (ax - cx_) * (qy - cy_)) / np.where(good, den, 1.0)
        l2 = 1.0 - l0 - l1
        inside = good & (l0 >= -1e-4) & (l1 >= -1e-4) & (l2 >= -1e-4)
        if not inside.any():
            start = stop
            continue
        sel = np.nonzero(inside)[0]
        ti, px, py = ti[sel], px[sel], py[sel]
        l = np.stack([l0[sel], l1[sel], l2[sel]], axis=1)
        z = d[ti]
        wgt = l / z
        wgt /= wgt.sum(axis=1, keepdims=True)                        # perspective-correct weights
        if vn is not None:
            nrm = (vn[tris[ti]] * wgt[:, :, None]).sum(axis=1)
            nl = np.linalg.norm(nrm, axis=1)
            nrm = nrm / np.where(nl > 1e-9, nl, 1.0)[:, None]
        else:
            nrm = fnu[ti]
        light = 0.35 + 0.65 * np.abs(nrm @ f)
        rgb = np.full((len(ti), 3), 170.0)
        keep = np.ones(len(ti), bool)
        if textured and mesh.tri_mat is not None:
            uv = (mesh.uvs[tris[ti]].astype(np.float64) * wgt[:, :, None]).sum(axis=1)
            mats = mesh.tri_mat[ti]
            for m in np.unique(mats):
                sub = np.nonzero(mats == m)[0]
                tex = mesh.textures[m] if 0 <= m < len(mesh.textures) else None
                if tex is None:
                    rgb[sub] = 160.0
                    continue
                th, tw = tex.shape[:2]
                tx = np.floor(uv[sub, 0] * tw).astype(np.int64) % tw
                ty = np.floor(uv[sub, 1] * th).astype(np.int64) % th
                texel = tex[ty, tx]
                rgb[sub] = texel[:, :3]
                keep[sub] = texel[:, 3] >= 100
        col = np.clip(rgb * light[:, None], 0, 255).astype(np.uint8)
        buf[py[keep], px[keep]] = col[keep]
        start = stop
    return Image.fromarray(buf, "RGB")
