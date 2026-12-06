"""Small Tk/ttk helpers so every tool resizes the same way. No styling: plain widgets, snappy.

    ScrollFrame      a panel that scrolls and stretches to the window width (put the content in .body)
    WrapLabel        a label that re-wraps its text when its width changes
    Collapsible      a group with a header you click to fold it (content in .body)
    WrapBar          a toolbar of buttons that flows into more rows when the window is narrow
    paned(...)       resizable split panes (the sash can be dragged), weights say who gets the spare room
    set_min_size     window minimum so panels cannot be squeezed to nothing
"""
import tkinter as tk
from tkinter import ttk


def set_min_size(win, w=640, h=420):
    win.minsize(w, h)


def paned(parent, orient="horizontal", panes=()):
    """ttk.PanedWindow with panes = [(widget, weight), ...]. Use pack/grid with fill on the returned widget."""
    pw = ttk.PanedWindow(parent, orient=tk.HORIZONTAL if orient.startswith("h") else tk.VERTICAL)
    for widget, weight in panes:
        pw.add(widget, weight=weight)
    return pw


class WrapLabel(ttk.Label):
    """Label that wraps at its own width. Pack/grid it with fill='x' (sticky 'ew') so it gets the width to wrap at."""
    def __init__(self, parent, text="", **kw):
        super().__init__(parent, text=text, justify=tk.LEFT, wraplength=400, **kw)   # 400 until the real width is known
        self.bind("<Configure>", self._wrap)

    def _wrap(self, event):
        w = max(event.width - 4, 40)
        if int(float(self.cget("wraplength") or 0)) != w:
            self.configure(wraplength=w)


class ScrollFrame(ttk.Frame):
    """Scrolling panel. The body is as wide as the panel (so groups stretch and text wraps); a scrollbar appears only
    when the content is taller than the panel."""
    def __init__(self, parent, **kw):
        super().__init__(parent, **kw)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        self.vbar = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._set_vbar)
        self.body = ttk.Frame(self.canvas)
        self._win = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.body.bind("<Configure>", self._on_body)
        self.canvas.bind("<Configure>", self._on_canvas)
        for w in (self.canvas, self.body):
            w.bind("<Enter>", self._wheel_on)
            w.bind("<Leave>", self._wheel_off)
        self._vbar_shown = False

    def _set_vbar(self, lo, hi):
        self.vbar.set(lo, hi)
        need = not (float(lo) <= 0.0 and float(hi) >= 1.0)
        if need and not self._vbar_shown:
            self.vbar.pack(side=tk.RIGHT, fill=tk.Y, before=self.canvas)
            self._vbar_shown = True
        elif not need and self._vbar_shown:
            self.vbar.pack_forget()
            self._vbar_shown = False

    def _on_body(self, _e):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, e):
        self.canvas.itemconfigure(self._win, width=e.width)

    def _wheel_on(self, _e):
        self.canvas.bind_all("<MouseWheel>", self._wheel)
        self.canvas.bind_all("<Button-4>", self._wheel)
        self.canvas.bind_all("<Button-5>", self._wheel)

    def _wheel_off(self, _e):
        for s in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.canvas.unbind_all(s)

    def _wheel(self, e):
        if self._vbar_shown:
            step = -1 if (e.num == 4 or getattr(e, "delta", 0) > 0) else 1
            self.canvas.yview_scroll(step * 3, "units")


class Collapsible(ttk.Frame):
    def __init__(self, parent, title, open=True):
        super().__init__(parent)
        self._title = title
        self._btn = ttk.Button(self, command=self.toggle, style="Toolbutton")
        self._btn.pack(fill=tk.X)
        self.body = ttk.Frame(self, padding=(10, 2, 2, 4))
        self._open = False
        if open:
            self.toggle()
        else:
            self._refresh()

    def _refresh(self):
        self._btn.configure(text=("v " if self._open else "> ") + self._title)

    def toggle(self):
        self._open = not self._open
        if self._open:
            self.body.pack(fill=tk.BOTH, expand=True)
        else:
            self.body.pack_forget()
        self._refresh()

    @property
    def is_open(self):
        return self._open


class WrapBar(ttk.Frame):
    """Toolbar that puts its widgets left to right and starts a new row when the window is too narrow.
    Create the children with the bar as parent, then call add(widget)."""
    def __init__(self, parent, padx=2, pady=2):
        super().__init__(parent)
        self._items = []
        self._padx, self._pady = padx, pady
        self.bind("<Configure>", lambda e: self._layout(e.width))

    def add(self, widget):
        self._items.append(widget)
        self._layout(self.winfo_width())
        return widget

    def _layout(self, width):
        if not self._items:
            return
        x, row, col = 0, 0, 0
        for w in self._items:
            need = w.winfo_reqwidth() + 2 * self._padx
            if col and x + need > width:
                row += 1
                x, col = 0, 0
            w.grid(row=row, column=col, padx=self._padx, pady=self._pady, sticky="w")
            x += need
            col += 1
