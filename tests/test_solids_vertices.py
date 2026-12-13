import _paths  # noqa: F401
import pathlib
import random
import struct
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

import numpy as np  # noqa: E402

from common.mpk import solids as S  # noqa: E402


class VectorisedVerticesMatchTheOldReader(unittest.TestCase):
    def test_every_layout(self):
        rnd = random.Random(3)
        for effect, layout in S._LAYOUTS.items():
            need = max(off + 4 * S._WIDTH[f] for f, off in layout.items())
            for stride in (need, need + 8, need + 20):
                n = 25
                raw = bytes(rnd.randrange(256) for _ in range(n * stride))
                # floats made of random bytes can be NaN: use a clean buffer instead
                buf = bytearray()
                for i in range(n):
                    row = bytearray(stride)
                    for f, off in layout.items():
                        for k in range(S._WIDTH[f]):
                            if f == "color":
                                struct.pack_into("<I", row, off, rnd.randrange(2 ** 32))
                            else:
                                struct.pack_into("<f", row, off + 4 * k, rnd.uniform(-50, 50))
                    buf += row
                vs = S.VertexSet(n)
                S._fill_vertices(vs, memoryview(bytes(buf)), 0, n, stride, effect, 0)
                for i in range(n):
                    old = S._read_vertex(bytes(buf), i * stride, effect)
                    old = old[0] if isinstance(old, tuple) else old
                    new = vs[i]
                    for f in S.VertexSet.FIELDS:
                        a, b = getattr(old, f), getattr(new, f)
                        if f == "color":
                            self.assertEqual(a, b, (effect, f))
                        elif a is None:
                            self.assertIsNone(b, (effect, f))
                        else:
                            self.assertTrue(np.allclose(a, b), (effect, f, a, b))

    def test_too_small_a_buffer_is_an_error_not_a_crash(self):
        vs = S.VertexSet(10)
        with self.assertRaises(ValueError):
            S._fill_vertices(vs, memoryview(bytes(100)), 0, 10, 36, S.EFFECT_WORLD_SHADER, 0)

    def test_vertex_set_acts_like_a_list_of_vertices(self):
        vs = S.VertexSet(3)
        vs.position[:] = [[1, 2, 3], [4, 5, 6], [7, 8, 9]]
        self.assertEqual(len(vs), 3)
        self.assertEqual(vs[1].position, (4.0, 5.0, 6.0))
        self.assertEqual([v.position[0] for v in vs[1:]], [4.0, 7.0])
        self.assertEqual(len(list(vs)), 3)
        self.assertTrue(vs)
        self.assertFalse(S.VertexSet(0))


class RealCar(unittest.TestCase):
    """The block-packed solid list of a real car file (set CAR_FILES to a folder with GEOMETRY.BIN)."""
    def test_geometry_bin(self):
        import os
        folder = os.environ.get("CAR_FILES")
        if not folder or not (pathlib.Path(folder) / "GEOMETRY.BIN").exists():
            self.skipTest("set CAR_FILES to a folder with a car's GEOMETRY.BIN")
        from common.chunk.find import find_chunks
        d = (pathlib.Path(folder) / "GEOMETRY.BIN").read_bytes()
        ch = find_chunks(d, 0x80134000)
        objs = S.read_object_pack(d, ch[0][0], ch[0][1])
        self.assertGreater(len(objs), 100)
        names = [o.name for o in objs]
        self.assertTrue(any(n.endswith("_A") for n in names))
        self.assertTrue(any("_KIT00_" in n for n in names))
        o = next(o for o in objs if o.materials and len(o.materials[0].indices))
        vs = o.vertex_sets[0]
        self.assertGreater(len(vs), 0)
        self.assertTrue(np.isfinite(vs.position).all())
        self.assertLess(int(o.materials[0].indices.max()), len(vs))     # indices point inside the vertex set


if __name__ == "__main__":
    unittest.main()
