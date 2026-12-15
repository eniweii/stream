import _paths  # noqa: F401
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

from common.ui import prefs  # noqa: E402


class PrefsTests(unittest.TestCase):
    def test_roundtrip_and_bad_values(self):
        old = prefs._PATH
        with tempfile.TemporaryDirectory() as d:
            prefs._PATH = os.path.join(d, "s", "ui.json")
            try:
                self.assertEqual(prefs.load(), {"renderer": "auto", "freeze_after": 30, "device": "", "dx9dec": "", "shader_detail": 3})
                prefs.save(renderer="gpu")
                prefs.save(freeze_after=5, device="X|Vulkan")
                self.assertEqual(prefs.load(), {"renderer": "gpu", "freeze_after": 5, "device": "X|Vulkan", "dx9dec": "", "shader_detail": 3})
                with open(prefs._PATH, "w") as f:
                    f.write('{"renderer": "vulkan2", "freeze_after": -4, "device": 7}')
                self.assertEqual(prefs.load(), {"renderer": "auto", "freeze_after": 30, "device": "", "dx9dec": "", "shader_detail": 3})
            finally:
                prefs._PATH = old


if __name__ == "__main__":
    unittest.main()
