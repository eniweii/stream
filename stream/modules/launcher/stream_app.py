"""The stream window: title and game folder chip on top, tabs below (Files, Tools, ... each its own app), key hints at the bottom.

Tabs are built when first shown and frozen after a while hidden (Settings: freeze time), so many tools can sit in one window.
"""
import pathlib
import sys
import tkinter as tk
from tkinter import filedialog
from tkinter import ttk

ROOT = pathlib.Path(__file__).resolve().parents[3]
HERE = pathlib.Path(__file__).resolve().parent
for _p in (str(ROOT), str(HERE), str(ROOT / "stream" / "modules" / "files"), str(ROOT / "stream" / "modules" / "textures"), str(ROOT / "stream" / "modules" / "models"), str(ROOT / "stream" / "modules" / "world")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from common.game.context import GameContext          # noqa: E402
from common.ui.game_box import GameBox               # noqa: E402
from common.ui.tabs import PlaceholderTab, TabHost   # noqa: E402
from common.ui.tk_ui import WrapLabel, set_min_size  # noqa: E402
from common.ui import prefs                          # noqa: E402
import tools_tab                                     # noqa: E402
import files_tab                                     # noqa: E402
import textures_tab                                  # noqa: E402
import models_tab                                    # noqa: E402
import world_tab                                     # noqa: E402

# (title, what it will be); tabs that are not built yet say so
FUTURE = [
    ("Sounds", "Sound banks and the sound zones."),
    ("Database", "The attribute bins (vault): browse classes and collections, races with their language strings."),
    ("Export", "Writes the middleman files (and the dump folder outputs/dumps/<game>-<date>) for the BeamNG tools. The export components will be run from here; for now run them from the Tools tab."),
]


class StreamApp(object):
    def __init__(self, root, ctx=None, freeze_after=None, renderer=None):
        self.root = root
        saved = prefs.load()
        freeze_after = saved["freeze_after"] if freeze_after is None else freeze_after
        renderer = saved["renderer"] if renderer is None else renderer
        device = saved["device"]
        self.ctx = ctx if ctx is not None else GameContext()
        root.title("Stream")
        set_min_size(root, 640, 420)
        root.geometry("1100x700")

        top = ttk.Frame(root)
        top.pack(fill=tk.X, padx=8, pady=(8, 2))
        ttk.Label(top, text="stream", font=("TkDefaultFont", 15, "bold")).pack(side=tk.LEFT)
        self.chip = ttk.Button(top, text="", command=self.open_game_dialog)
        self.chip.pack(side=tk.LEFT, padx=8)
        ttk.Button(top, text="Settings", command=self.open_settings).pack(side=tk.RIGHT)

        self.host = TabHost(root, self.ctx, freeze_after=freeze_after)
        self.host.renderer = renderer
        self.host.device = device
        self.host.pack(fill=tk.BOTH, expand=True)
        self.files = files_tab.FilesTab(self.host)
        self.tools = tools_tab.ToolsTab(self.host)
        self.host.add(self.files)
        self.host.add(self.tools)
        self.textures = textures_tab.TexturesTab(self.host)
        self.host.add(self.textures)
        self.models = models_tab.ModelsTab(self.host)
        self.host.add(self.models)
        self.world = world_tab.WorldTab(self.host)
        self.host.add(self.world)
        for key, rel in tools_tab.registry.PLACEHOLDERS:
            comp = tools_tab.load_placeholder(rel)
            if key == "apt":            # one tab for both: Apt and FNG are linked in together later
                self.host.add(PlaceholderTab(self.host, "FNG / Apt", comp.description + " The FNG player comes with it.", comp))
        for title, text in FUTURE:
            self.host.add(PlaceholderTab(self.host, title, text))
        self.ctx.listen(self._chip_text)
        self._chip_text()
        self.host.show(0)
        root.protocol("WM_DELETE_WINDOW", self._close)
        self._dialog = None

    def _chip_text(self):
        folder = self.ctx.folder
        self.chip.configure(text=("%s  [%s]" % (folder, self.ctx.game.title())) if folder else "Choose the game folder ...")

    def open_game_dialog(self):
        if self._dialog is not None and self._dialog.winfo_exists():
            self._dialog.lift()
            return self._dialog
        dlg = self._dialog = tk.Toplevel(self.root)
        dlg.title("Game")
        dlg.transient(self.root)
        set_min_size(dlg, 480, 160)
        box = GameBox(dlg, context=self.ctx)
        box.pack(fill=tk.X, padx=8, pady=8)
        ttk.Button(dlg, text="Close", command=dlg.destroy).pack(anchor="e", padx=8, pady=(0, 8))
        return dlg

    def open_settings(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("Settings")
        dlg.transient(self.root)
        set_min_size(dlg, 520, 250)
        f = ttk.Frame(dlg, padding=8)
        f.pack(fill=tk.BOTH, expand=True)
        f.columnconfigure(0, weight=1)
        ttk.Label(f, text="Freeze a tab after it has been hidden for (seconds)").grid(row=0, column=0, sticky="w")
        var = tk.IntVar(value=int(self.host.freeze_after))

        def set_freeze(*_):
            try:
                self.host.freeze_after = max(int(var.get()), 0)
                prefs.save(freeze_after=self.host.freeze_after)
            except (tk.TclError, ValueError):
                pass
        sp = ttk.Spinbox(f, from_=0, to=3600, textvariable=var, width=6, command=set_freeze)
        sp.grid(row=0, column=1, padx=6)
        sp.bind("<FocusOut>", set_freeze)

        ttk.Label(f, text="Renderer for 3D views").grid(row=1, column=0, sticky="w", pady=(10, 0))
        names = {"Auto (GPU when there is one)": "auto", "GPU (Vulkan / Metal / DirectX)": "gpu", "CPU (no GPU needed)": "cpu"}
        rvar = tk.StringVar(value=next(k for k, v in names.items() if v == self.host.renderer))
        rcombo = ttk.Combobox(f, textvariable=rvar, values=list(names), state="readonly", width=34)
        rcombo.grid(row=2, column=0, columnspan=2, sticky="w")

        ttk.Label(f, text="Graphics device").grid(row=3, column=0, sticky="w", pady=(10, 0))
        dvar = tk.StringVar()
        dcombo = ttk.Combobox(f, textvariable=dvar, state="readonly", width=60)
        dcombo.grid(row=4, column=0, columnspan=2, sticky="ew")
        info = WrapLabel(f, text="")
        info.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Button(f, text="Close", command=dlg.destroy).grid(row=8, column=1, sticky="e", pady=8)
        ttk.Label(f, text="dx9dec folder (the game's shaders are built with it)").grid(row=6, column=0, sticky="w", pady=(10, 0))
        saved = prefs.load()
        xvar = tk.StringVar(value=saved["dx9dec"])
        line = ttk.Frame(f)
        line.grid(row=7, column=0, columnspan=2, sticky="ew")
        line.columnconfigure(0, weight=1)

        def set_dx9dec(*_):
            prefs.save(dx9dec=xvar.get().strip())

        def browse_dx9dec():
            d = filedialog.askdirectory(title="Folder that holds dx9dec", parent=dlg)
            if d:
                xvar.set(d)
                set_dx9dec()
        entry = ttk.Entry(line, textvariable=xvar)
        entry.grid(row=0, column=0, sticky="ew")
        entry.bind("<FocusOut>", set_dx9dec)
        entry.bind("<Return>", set_dx9dec)
        ttk.Button(line, text="Browse...", command=browse_dx9dec).grid(row=0, column=1, padx=4)
        ttk.Label(line, text="Shader detail").grid(row=0, column=2, padx=(8, 2))
        lvar = tk.StringVar(value="High" if saved["shader_detail"] == 3 else "Medium")
        level = ttk.Combobox(line, textvariable=lvar, values=["High", "Medium"], state="readonly", width=8)
        level.grid(row=0, column=3)
        level.bind("<<ComboboxSelected>>", lambda _e: prefs.save(shader_detail=3 if lvar.get() == "High" else 2))
        keys = [""]

        def fill():
            """List the graphics devices the render process can see (it starts with the first 3D view or with this dialog)."""
            if not dlg.winfo_exists():
                return
            eng = self.host.engine()
            eng.start()
            eng.poll()                      # the render process says hello here when no 3D view is polling it
            if not eng.ready:
                dlg.after(150, fill)
                info.configure(text="Looking for graphics devices ...")
                return
            labels = ["Automatic (the best device)"] + [a["label"] for a in eng.adapters]
            keys[:] = [""] + [a["key"] for a in eng.adapters]
            dcombo.configure(values=labels, state="readonly" if self.host.renderer != "cpu" else "disabled")
            dvar.set(labels[keys.index(self.host.device)] if self.host.device in keys else labels[0])
            text = "In use: %s." % eng.info
            if eng.note:
                text += " " + eng.note[0].upper() + eng.note[1:] + "."
            if not eng.adapters:
                text += " Without a graphics device the CPU renderer is used."
            info.configure(text=text)

        def renderer_changed(_e=None):
            self.host.set_renderer(names[rvar.get()])
            prefs.save(renderer=self.host.renderer)
            fill()

        def device_changed(_e=None):
            key = keys[max(dcombo.current(), 0)]
            self.host.set_renderer(self.host.renderer, key)
            prefs.save(device=key)
            fill()
        rcombo.bind("<<ComboboxSelected>>", renderer_changed)
        dcombo.bind("<<ComboboxSelected>>", device_changed)
        dlg.fill, dlg.device_combo, dlg.info_label = fill, dcombo, info
        fill()
        return dlg

    def shutdown(self):
        self.tools.stop()
        self.host.shutdown()

    def _close(self):
        self.shutdown()
        self.root.quit()                # the main loop ends in any case, even if a widget cannot be taken down cleanly
        try:
            self.root.destroy()
        except tk.TclError:             # newer Tk versions refuse to delete a command that was deleted already: nothing is left to clean up
            pass


def run():
    root = tk.Tk()
    StreamApp(root)
    root.mainloop()
