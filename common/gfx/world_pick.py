"""Which object of the streamed world is under a point of the picture, and what is known about it. A ray against the triangles of
every drawn instance (on the CPU, only when clicked). Cut-out and see-through parts count as solid."""
import numpy as np

from ..shaders.build import CARBON_EFFECTS
from ..tracks import scenery
from . import world_data


def ray(cam, w, h, px, py):
    """(origin, direction) through the pixel (px, py) of a w x h picture: the inverse of gpu.view_proj."""
    eye, f, right, up = cam.basis()
    t = np.tan(cam.fov / 2.0)
    d = f + right * ((2.0 * px / w - 1.0) * t * w / float(h)) + up * ((1.0 - 2.0 * py / h) * t)
    return np.asarray(eye, float), d / np.linalg.norm(d)


def triangles_hit(pos, tri, origin, direction):
    """(distance along the ray, triangle) of the nearest triangle hit, or (inf, -1). Both sides count."""
    a = pos[tri[:, 0]].astype(float)
    e1, e2 = pos[tri[:, 1]] - a, pos[tri[:, 2]] - a
    p = np.cross(direction, e2)
    det = np.einsum("ij,ij->i", e1, p)
    ok = np.abs(det) > 1e-12
    inv = 1.0 / np.where(ok, det, 1.0)
    s = origin - a
    u = np.einsum("ij,ij->i", s, p) * inv
    q = np.cross(s, e1)
    v = (q @ direction) * inv
    t = np.einsum("ij,ij->i", e2, q) * inv
    t = np.where(ok & (u >= -1e-6) & (v >= -1e-6) & (u + v <= 1 + 1e-6) & (t > 0), t, np.inf)
    i = int(np.argmin(t))
    return (float(t[i]), i) if np.isfinite(t[i]) else (np.inf, -1)


def solid_of(gpu, s, index):
    """The hash of the solid an instance is drawn with at the current level of detail (0 = none loaded)."""
    lod = gpu.options["lod"]
    keys = s.data.info_keys[s.data.info_index[index]].tolist()
    order = sorted(range(4), key=lambda i: (abs(i - lod), i))
    return next((keys[i] for i in order if keys[i] and keys[i] in gpu.meshes), 0)


def pick(gpu, cam, w, h, px, py):
    """(section number, instance index, part number) of the nearest drawn instance under the pixel, or None."""
    origin, direction = ray(cam, w, h, px, py)
    best, found, boxes = np.inf, None, {}
    for number, s in gpu.sections.items():
        if s.instances is None or s.source is None or not len(s.source):
            continue
        rows = s.trans
        if s.moving and gpu.options["animations"]:
            rows = rows.copy()
            for row, node in s.moving:
                rows[row] = node.row_at(gpu.clock)
        for row, index in enumerate(s.source):
            solid = solid_of(gpu, s, index)
            mesh = gpu.meshes.get(solid)
            if mesh is None:
                continue
            m = rows[row].astype(float).reshape(3, 4)       # world = a @ v + t
            try:
                back = np.linalg.inv(m[:, :3])
            except np.linalg.LinAlgError:
                continue
            o, d = back @ (origin - m[:, 3]), back @ direction     # the distance along the ray stays the same
            if solid not in boxes:
                boxes[solid] = (mesh["pos"].min(axis=0), mesh["pos"].max(axis=0))
            lo, hi = boxes[solid]
            inv = 1.0 / np.where(np.abs(d) < 1e-12, 1e-12, d)
            t0, t1 = (lo - o) * inv, (hi - o) * inv
            near, far = np.minimum(t0, t1).max(), np.maximum(t0, t1).min()
            if far < max(near, 0.0) or near > best:
                continue
            t, tri = triangles_hit(mesh["pos"], mesh["indices"].reshape(-1, 3), o, d)
            if t < best:
                part = next((i for i, p in enumerate(mesh["parts"]) if p[1] <= tri * 3 < p[1] + p[2]), 0)
                best, found = t, (number, int(index), part)
    return _light_under(gpu, origin, direction, best) or found


def _light_under(gpu, origin, direction, limit):
    """("light", section number, index) of the light marker the ray passes, in front of the surface at distance limit."""
    if not gpu.options["lights"]:
        return None
    best, found = np.inf, None
    for number, s in gpu.sections.items():
        for i, light in enumerate(s.data.lights):
            to = np.asarray(light["position"], float) - origin
            t = float(to @ direction)
            near = max(0.6, 0.012 * t)          # the marker, or a few pixels of it when far
            if 0.0 < t < min(best, limit + near) and np.linalg.norm(to - direction * t) < near:
                best, found = t, ("light", number, i)
    return found


def _named(gpu, key):
    t = gpu.textures.get(key)
    return "-" if not key else "0x%08X %s" % (key, t["name"] if t else "(not loaded)")


def _flags(value):
    return "0x%08X %s" % (value, ", ".join(scenery.decode_instance_flags(value)))


def describe_light(light):
    """[(property, value)] of a light-pack light."""
    colour = light["colour"]
    return [("Name", light["name"]), ("Light", "0x%08X" % light["name_hash"]), ("Type", "%d" % light["type"]),
            ("Section", "%d" % light["section"]), ("Position", "%.2f, %.2f, %.2f" % tuple(light["position"])),
            ("Colour", "%d, %d, %d, %d" % tuple(colour)), ("Size", "%.2f" % light["size"]), ("Intensity", "%.2f" % light["intensity"]),
            ("Far start", "%.2f" % light["far_start"]), ("Far end", "%.2f" % light["far_end"]), ("Falloff", "%.2f" % light["falloff"]),
            ("Direction", "%.2f, %.2f, %.2f" % tuple(light["direction"])), ("Exclude name", "0x%08X" % light["exclude_hash"])]


def describe(gpu, found):
    """[(property, value)] of a picked instance."""
    if found[0] == "light":
        return describe_light(gpu.sections[found[1]].data.lights[found[2]])
    number, index, part = found
    s = gpu.sections[number]
    d = s.data
    info = int(d.info_index[index])
    name, radius, hierarchy = d.details[info]
    solid = solid_of(gpu, s, index)
    mesh = gpu.meshes[solid]
    flags, guid = int(d.flags[index]), int(d.guids[index])
    sec, inst = [int(v) for v in d.ids[index]]
    row = d.transforms[index]
    out = [("Name", name), ("Solid", "0x%08X %s" % (solid, mesh["name"])), ("Section", "%d" % sec), ("Instance", "%d" % inst),
           ("Scenery GUID", "0x%08X" % guid), ("Position", "%.2f, %.2f, %.2f" % (row[3], row[7], row[11])),
           ("Radius", "%.2f" % radius), ("Hierarchy", "0x%08X" % hierarchy), ("Flags", "0x%08X" % flags)]
    out += [("  flag", n) for n in scenery.decode_instance_flags(flags)]
    out.append(("Hidden", ", ".join(scenery.decode_instance_flags(int(world_data.hidden_bits(s.data)[index]))) or "no"))
    out += [("Group", "%s, sets %s" % (g, _flags(f))) for g, f in gpu.group_names.get((sec, inst), ())] or [("Group", "none")]
    node = gpu.anim_bank.by_guid.get(guid) if guid else None
    if node is None:
        out.append(("Moving", "no"))
    else:
        kind = "%d authored frames" % node.key_frame_count if node.key_frame_count else "speed %s, angle %d" % (
            tuple(node.rotation_speed), node.initial_angle)
        out.append(("Moving", kind + (" (static node)" if node.rows() is None else "")))
    out += [("LOD %s" % "ABCD"[i], "0x%08X" % k) for i, k in enumerate(d.info_keys[info].tolist()) if k]
    out.append(("Vertices", "%d, %d triangles" % (len(mesh["pos"]), len(mesh["indices"]) // 3)))
    for i, (diffuse, _i0, _ni, effect, normal) in enumerate(mesh["parts"]):
        mark = " (clicked)" if i == part else ""
        out.append(("Part %d%s" % (i, mark), "effect %d %s" % (effect, CARBON_EFFECTS.get(effect, ""))))
        out.append(("  diffuse", _named(gpu, diffuse)))
        if normal:
            out.append(("  normal", _named(gpu, normal)))
    return out
