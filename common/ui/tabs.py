"""A tabbed host for several tools in one window. Tabs are built when first shown and frozen when they have been hidden for a while.

    host = TabHost(parent, ctx, freeze_after=30)
    host.add(MyTab(host)); host.show(0)

A tab is a Tab: build(parent) once, on_show/on_hide when it comes and goes, suspend() to give its memory back (return True when it did)
and resume() to get it again. A tab that is busy returns False from suspend() and stays as it is.
Keys: Left/Right switch tab, Esc goes back inside the tab, / goes to the tab's search box (not while typing in a field).
"""
import time
import tkinter as tk
from tkinter import ttk


class Tab(object):
    title = "Tab"

    def __init__(self, host):
        self.host = host
        self.frame = None
        self.frozen = False
        self.hidden_at = None

    def build(self, parent):
        raise NotImplementedError

    def on_show(self):
        pass

    def on_hide(self):
        pass

    def suspend(self):
        return False

    def resume(self):
        pass

    def game_changed(self):
        pass

    def status_text(self):
        return ""

    def on_escape(self):
        return False

    def focus_search(self):
        return False

    def open_path(self, path, **options):
        """Open this file in the tab (the host shows the tab first). Tabs that open files override this."""


class PlaceholderTab(Tab):
    """A tab that is not built yet: says what it will be and what it receives."""
    def __init__(self, host, title, text, component=None):
        super().__init__(host)
        self.title, self.text, self.component = title, text, component

    def build(self, parent):
        from common.ui.tk_ui import WrapLabel
        f = ttk.Frame(parent, padding=12)
        ttk.Label(f, text=self.title, font=("TkDefaultFont", 12, "bold")).pack(anchor="w")
        WrapLabel(f, text=self.text).pack(fill=tk.X, pady=6)
        self.out = WrapLabel(f, text="")
        if self.component is not None:
            ttk.Button(f, text="Open", command=self._open).pack(anchor="w")
        self.out.pack(fill=tk.X, pady=6)
        return f

    def _open(self):
        ctx = self.host.ctx
        gf = ctx.game_folder()
        vault = None
        if gf is not None:
            try:
                vault = gf.vault()
            except (OSError, ValueError, KeyError):
                vault = None
        try:
            self.component.open(gf, vault)
        except NotImplementedError as exc:
            self.out.configure(text=str(exc))


class TabHost(ttk.Frame):
    HINTS = (("Esc", "Back"), ("\u2190 \u2192", "Tab"), ("\u2191 \u2193", "List"), ("/", "Search"))

    def __init__(self, parent, ctx, freeze_after=30):
        super().__init__(parent)
        self.ctx = ctx
        self.freeze_after = freeze_after
        self.tabs = []
        self.current = -1
        self.first = 0
        self._var = tk.IntVar(value=-1)
        self._afters = set()
        self.renderer = "auto"             # "auto", "gpu" or "cpu": which backend the render engine uses
        self.device = ""                   # graphics device (an adapter key), "" = the best one
        self._engine = None
        ctx.listen(self._game_changed)

        bar = ttk.Frame(self)
        bar.pack(fill=tk.X, padx=4)
        self.prev_btn = ttk.Button(bar, text="\u2039", width=2, command=lambda: self._scroll(-1))
        self.prev_btn.pack(side=tk.LEFT)
        self.next_btn = ttk.Button(bar, text="\u203a", width=2, command=lambda: self._scroll(1))
        self.next_btn.pack(side=tk.RIGHT)
        self.strip = ttk.Frame(bar)
        self.strip.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        self.strip.bind("<Configure>", lambda e: self._layout_tabs_safely())
        self._buttons = []

        self.content = ttk.Frame(self)
        self.content.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        status = ttk.Frame(self)
        status.pack(fill=tk.X, padx=4, pady=(0, 4))
        self.hints = ttk.Label(status, text="    ".join("[%s] %s" % h for h in self.HINTS))
        self.hints.pack(side=tk.LEFT)
        self.status = ttk.Label(status, text="", relief=tk.SUNKEN, anchor="w", width=28)
        self.status.pack(side=tk.RIGHT)

        top = self.winfo_toplevel()
        top.bind("<Left>", lambda e: self._key(e, -1))
        top.bind("<Right>", lambda e: self._key(e, 1))
        top.bind("<Escape>", self._escape)
        top.bind("<slash>", self._slash)
        self.later(4000, self._tick)

    def later(self, ms, fn):
        """after() that shutdown() can cancel: tabs use this for their polling timers."""
        def run():
            self._afters.discard(aid)
            try:
                fn()
            except tk.TclError:
                pass                      # the window is going away
        aid = self.after(ms, run)
        self._afters.add(aid)
        return aid

    def engine(self):
        """The render engine shared by every 3D view of the window (its own process, started on first use)."""
        if self._engine is None:
            from common.gfx.engine import Engine
            self._engine = Engine(self.renderer, self.device)
        return self._engine

    def set_renderer(self, backend, device=None):
        """Change the render backend and/or graphics device: the engine is started again and every view sends its scene to the new one."""
        device = self.device if device is None else device
        if backend != self.renderer or device != self.device:
            self.renderer, self.device = backend, device
            if self._engine is not None:
                self._engine.close()
                self._engine = None

    def shutdown(self):
        if self._engine is not None:
            self._engine.close()
            self._engine = None
        for aid in list(self._afters):
            try:
                self.after_cancel(aid)
            except tk.TclError:
                pass
        self._afters.clear()

    # ----------------------------------------------------------------------------------------- tabs
    def add(self, tab):
        self.tabs.append(tab)
        b = ttk.Radiobutton(self.strip, text=tab.title, style="Toolbutton", variable=self._var, value=len(self.tabs) - 1,
                            command=lambda i=len(self.tabs) - 1: self.show(i))
        self._buttons.append(b)
        self._layout_tabs()
        return tab

    def show(self, index):
        if isinstance(index, str):
            index = next(i for i, t in enumerate(self.tabs) if t.title == index)
        if index == self.current or not 0 <= index < len(self.tabs):
            self._var.set(self.current)
            return
        if self.current >= 0:
            old = self.tabs[self.current]
            old.on_hide()
            old.hidden_at = time.time()
            old.frame.pack_forget()
        tab = self.tabs[index]
        if tab.frame is None:
            tab.frame = tab.build(self.content)
        if tab.frozen:
            tab.resume()
            tab.frozen = False
        tab.hidden_at = None
        tab.frame.pack(fill=tk.BOTH, expand=True)
        self.current = index
        self._var.set(index)
        self._layout_tabs(ensure=True)
        tab.on_show()
        self.set_status(tab.status_text())

    def open_in(self, title, path, **options):
        """Show the tab with this title and hand it a file (context menu actions: Open in Textures / Models ...)."""
        self.show(title)
        tab = next(t for t in self.tabs if t.title == title)
        tab.open_path(path, **options)
        return tab

    def set_status(self, text):
        self.status.configure(text=text)

    def _scroll(self, step):
        self.first = max(0, min(len(self.tabs) - 1, self.first + step))
        self._layout_tabs()

    def _layout_tabs_safely(self):
        try:
            self._layout_tabs()
        except tk.TclError:                  # the window is being taken down: its buttons are gone already
            pass

    def _layout_tabs(self, ensure=False):
        """ensure: the current tab must be visible (after show); arrows may scroll it out of sight."""
        for b in self._buttons:
            b.grid_forget()
        for c in range(len(self._buttons) + 1):
            self.strip.columnconfigure(c, weight=0, uniform="")
        width = self.strip.winfo_width()
        if width <= 1 or not self._buttons:
            return
        if ensure and self.current >= 0 and self.current < self.first:
            self.first = self.current
        while True:
            used, last = 0, self.first - 1
            for i in range(self.first, len(self._buttons)):
                need = self._buttons[i].winfo_reqwidth() + 4
                if used + need > width and i > self.first:
                    break
                used += need
                last = i
            if ensure and self.current > last and self.first < self.current:
                self.first += 1
                continue
            break
        for col, i in enumerate(range(self.first, last + 1)):
            self._buttons[i].grid(row=0, column=col, sticky="ew", padx=2)
            self.strip.columnconfigure(col, weight=1, uniform="tab")
        self.prev_btn.state(["!disabled" if self.first > 0 else "disabled"])
        self.next_btn.state(["!disabled" if last < len(self._buttons) - 1 else "disabled"])
        self.visible = (self.first, last)

    # ----------------------------------------------------------------------------------------- freezing
    def freeze_check(self):
        """Suspend every tab that has been hidden for freeze_after seconds. Returns the titles that were frozen."""
        now, out = time.time(), []
        for i, tab in enumerate(self.tabs):
            if i == self.current or tab.frame is None or tab.frozen or tab.hidden_at is None:
                continue
            if now - tab.hidden_at >= self.freeze_after and tab.suspend():
                tab.frozen = True
                out.append(tab.title)
        return out

    def _tick(self):
        self.freeze_check()
        self.later(4000, self._tick)

    def _game_changed(self):
        for i, tab in enumerate(self.tabs):
            if tab.frame is not None and not tab.frozen:
                tab.game_changed()

    # ----------------------------------------------------------------------------------------- keys
    @staticmethod
    def _typing(widget):
        return widget.winfo_class() in ("Entry", "TEntry", "Text", "TCombobox", "Spinbox", "TSpinbox")

    def _key(self, event, step):
        if self._typing(event.widget):
            return
        if self.tabs:
            self.show((self.current + step) % len(self.tabs))

    def _escape(self, event):
        if 0 <= self.current < len(self.tabs):
            self.tabs[self.current].on_escape()

    def _slash(self, event):
        if self._typing(event.widget) or not (0 <= self.current < len(self.tabs)):
            return
        if self.tabs[self.current].focus_search():
            return "break"
