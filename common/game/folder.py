"""The game folder: one place that finds the files of a game, whatever the letter case, and reads them.

    gf = GameFolder("D:/Games/Carbon", "CARBON")        # the game root; the GLOBAL folder itself is accepted too
    gf.attrib_paths()                                   # attribute bins of the game profile
    gf.regions()                                        # [(region, region_path, stream_path)] found in TRACKS
    data = gf.read("TRACKS/L5RA.BUN")                   # bytes (cached); packed files raise PackedError for now
    print(gf.report())

Read-only. Packed files (JDLZ, HUFF, COMP, RFPK, block files) are unpacked with common/pack; a file that cannot be unpacked raises
PackedError that names the packer and the reason, so a gap is never silent. read(rel, unpack=False) gives the file as it is.
"""
import os

from ..pack import unpack as _unpack
from . import profiles

MAX_CACHE = 160 * 1024 * 1024
class PackedError(Exception):
    pass


def packer_of(data):
    """Name of the whole-file packer of these bytes ('JDLZ', 'HUFF', 'COMP', 'RFPK', 'blocks'), '' if none."""
    return _unpack.packer(bytes(data[:24]))


class GameFolder(object):
    def __init__(self, root, game=profiles.DEFAULT_GAME):
        self.game = str(game).upper()
        self.profile = profiles.get(self.game)
        root = os.path.abspath(str(root))
        self.root, self.global_given = self._find_root(root)
        self._lists = {}
        self._cache = {}
        self._cache_bytes = 0
        self._vault = None

    # ----------------------------------------------------------------------------------------- finding
    def _find_root(self, folder):
        """(root, True if the folder given was the GLOBAL folder). Needs no exe name: the attribute bins decide."""
        if os.path.isdir(folder) and self._looks_like_global(folder):
            return os.path.dirname(folder), True
        return folder, False

    def _looks_like_global(self, folder):
        """Named GLOBAL, or holding any attribute bin of the game (a folder with one bin missing is still the GLOBAL folder)."""
        if os.path.basename(folder).lower() == profiles.GLOBAL_DIR.lower():
            return True
        have = set(n.lower() for n in os.listdir(folder))
        return any(n.lower() in have for n in self.profile["attrib_files"])

    def _ls(self, folder):
        if folder not in self._lists:
            try:
                self._lists[folder] = dict((n.lower(), n) for n in os.listdir(folder))
            except OSError:
                self._lists[folder] = {}
        return self._lists[folder]

    def refresh(self):
        """Forget the folder listings (files were added or removed behind our back)."""
        self._lists = {}

    def path(self, rel):
        """Real path of a file by its path below the root, any letter case ('global/GLOBALB.LZC'); None if missing."""
        cur = self.root
        for part in str(rel).replace("\\", "/").strip("/").split("/"):
            real = self._ls(cur).get(part.lower())
            if real is None:
                return None
            cur = os.path.join(cur, real)
        return cur

    def has(self, rel):
        return self.path(rel) is not None

    def global_dir(self):
        return self.path(profiles.GLOBAL_DIR) or (self.root if self.global_given else None)

    def tracks_dir(self):
        return self.path(profiles.TRACKS_DIR)

    # ----------------------------------------------------------------------------------------- game files
    def attrib_paths(self, strict=True):
        """Paths of the attribute bins of the game profile. strict: a missing one raises FileNotFoundError."""
        g = self.global_dir()
        paths = []
        for name in self.profile["attrib_files"]:
            real = self._ls(g).get(name.lower()) if g else None
            if real is None:
                if strict:
                    raise FileNotFoundError("%s not found in %s" % (name, g or os.path.join(self.root, profiles.GLOBAL_DIR)))
                continue
            paths.append(os.path.join(g, real))
        return paths

    def vault(self):
        """The attribute bins of this game as a common.vlt Database (read once, cached). FileNotFoundError when a bin is missing."""
        if self._vault is None:
            from ..vlt import reader
            self._vault = reader.load_files(self.attrib_paths(), self.game)
        return self._vault

    def regions(self):
        """[(region name, region .BUN, stream .BUN or None)] of TRACKS: X.BUN counts as a region when STREAMX.BUN exists."""
        t = self.tracks_dir()
        if not t:
            return []
        names = self._ls(t)
        out = []
        for low, real in sorted(names.items()):
            if not low.endswith(".bun") or low.startswith("stream"):
                continue
            stem = low[:-4]
            stream = names.get("stream%s.bun" % stem)
            if stream:
                out.append((real[:-4], os.path.join(t, real), os.path.join(t, stream)))
        return out

    # ----------------------------------------------------------------------------------------- reading
    def read(self, rel, unpack=True):
        p = self.path(rel)
        if p is None:
            raise FileNotFoundError("%s is not in the game folder %s" % (rel, self.root))
        st = os.stat(p)
        hit = self._cache.get(p)
        if hit and hit[0] == st.st_mtime:
            self._cache[p] = self._cache.pop(p)
            data = hit[1]
        else:
            with open(p, "rb") as f:
                data = f.read()
            self._remember(p, st.st_mtime, data)
        if unpack:
            name = packer_of(data)
            if name:
                try:
                    data = _unpack.unpack(data)
                except (ValueError, IndexError) as exc:
                    raise PackedError("%s is packed (%s) and could not be unpacked: %s" % (rel, name, exc))
        return data

    def _remember(self, p, mtime, data):
        self._cache[p] = (mtime, data)
        self._cache_bytes += len(data)
        while self._cache_bytes > MAX_CACHE and len(self._cache) > 1:
            k = next(iter(self._cache))
            self._cache_bytes -= len(self._cache.pop(k)[1])

    # ----------------------------------------------------------------------------------------- report
    def report(self):
        """What the folder has and what is missing for this game. Gaps are listed, never skipped."""
        lines = ["game: %s (%s)" % (self.game, self.profile["label"]), "root: %s" % self.root]
        g = self.global_dir()
        lines.append("GLOBAL: %s" % (g or "not found"))
        for name in self.profile["attrib_files"]:
            real = self._ls(g).get(name.lower()) if g else None
            lines.append("  %-16s %s" % (name, "ok" if real else "MISSING"))
        t = self.tracks_dir()
        lines.append("TRACKS: %s" % (t or "not found"))
        for region, rp, sp in self.regions():
            lines.append("  region %s (%s + %s)" % (region, os.path.basename(rp), os.path.basename(sp)))
        if t and not self.regions():
            lines.append("  no <region>.BUN with a STREAM<region>.BUN")
        if self.game in profiles.UNVERIFIED:
            lines.append("note: %s" % profiles.UNVERIFIED[self.game])
        return "\n".join(lines)
