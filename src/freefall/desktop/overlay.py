"""The companion: a full-screen, click-through, always-on-top layer that marks
the point the run is about to act on, and flashes red when the safety gate
refuses a line.

It is the Windows answer to the macOS app's flying cursor, without a second
process: the same thread that owns the window owns the overlay, and the run
posts points into the UI queue (`cli._run_async(on_event=...)`). The layer
never takes a click or a key: WS_EX_TRANSPARENT plus WS_EX_NOACTIVATE, one
transparent colour as its background, so only the ink is visible.
"""

from __future__ import annotations

import ctypes
import tkinter as tk
from ctypes import wintypes

KEY_COLOR = "#010203"  # the layer's transparent colour: never drawn in a mark
RING = "#5b8cff"
DENY = "#ff6b6b"
RING_MS = 1400
DENY_MS = 900
RING_RADIUS = 26

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wintypes.LONG
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
user32.SetWindowLongW.restype = wintypes.LONG
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND


def virtual_screen() -> tuple[int, int, int, int]:
    get = user32.GetSystemMetrics
    return get(SM_XVIRTUALSCREEN), get(SM_YVIRTUALSCREEN), get(SM_CXVIRTUALSCREEN), get(SM_CYVIRTUALSCREEN)


def _harden(hwnd: int) -> None:
    """Click-through, never activated, never in the taskbar."""
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(
        hwnd, GWL_EXSTYLE, style | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
    )


def mark_for(how: str) -> str:
    """The shape a mark takes: a dot for a press or a drag (the pointer is
    going there and acting), a bar for a scroll (the wheel, not the point),
    a ring with a crosshair for a bare move."""
    if how in {"mouse_down", "mouse_drag"}:
        return "dot"
    if how == "scroll":
        return "bar"
    return "ring"


class Companion:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.window: tk.Toplevel | None = None
        self.canvas: tk.Canvas | None = None
        self._hide_at = 0
        self._timer: str | None = None

    def _ensure(self) -> tk.Toplevel:
        if self.window is not None and self.window.winfo_exists():
            return self.window
        left, top, width, height = virtual_screen()
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-transparentcolor", KEY_COLOR)
        win.configure(bg=KEY_COLOR)
        win.geometry(f"{width}x{height}+{left}+{top}")
        win.update_idletasks()
        try:
            _harden(user32.GetParent(win.winfo_id()) or win.winfo_id())
        except Exception:
            pass  # a plain layer is still usable; it just may catch a click
        canvas = tk.Canvas(win, bg=KEY_COLOR, highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        win.withdraw()
        self.window, self.canvas = win, canvas
        return win

    def show_point(self, x: float, y: float, how: str = "mouse_move") -> None:
        """Mark a global point (physical pixels) for a moment. `how` decides
        the shape: a ring for a move, a filled dot for a press, a bar for a
        scroll."""
        try:
            win = self._ensure()
            assert self.canvas is not None
            left, top, _w, _h = virtual_screen()
            cx, cy = x - left, y - top
            self.canvas.delete("mark")
            shape = mark_for(how)
            if shape == "dot":
                r = 7
                self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=RING, outline="", tags="mark")
            elif shape == "bar":
                self.canvas.create_line(cx, cy - 18, cx, cy + 18, width=3, fill=RING, tags="mark")
                self.canvas.create_line(cx - 8, cy + 10, cx, cy + 20, cx + 8, cy + 10, fill=RING, width=3, tags="mark")
            else:
                r = RING_RADIUS
                self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=RING, width=2, tags="mark")
                self.canvas.create_line(cx - 32, cy, cx + 32, cy, fill=RING, tags="mark")
                self.canvas.create_line(cx, cy - 32, cx, cy + 32, fill=RING, tags="mark")
            win.deiconify()
            win.attributes("-topmost", True)
            self._expire(RING_MS)
        except Exception:
            pass  # the mark is a courtesy; a run never depends on it

    def flash(self, kind: str = "deny") -> None:
        """Colour the whole edge of the screen: red when the gate refused a
        line, a soft blue when a run starts acting."""
        try:
            win = self._ensure()
            assert self.canvas is not None
            left, top, width, height = virtual_screen()
            self.canvas.delete("flash")
            colour = DENY if kind == "deny" else RING
            self.canvas.create_rectangle(0, 0, width, height, outline=colour, width=6, tags="flash")
            win.deiconify()
            self._expire(DENY_MS)
        except Exception:
            pass

    def _expire(self, ms: int) -> None:
        if self._timer is not None:
            try:
                self.root.after_cancel(self._timer)
            except Exception:
                pass
        self._timer = self.root.after(ms, self._hide)

    def _hide(self) -> None:
        self._timer = None
        if self.window is not None and self.window.winfo_exists():
            if self.canvas is not None:
                self.canvas.delete("mark")
                self.canvas.delete("flash")
            self.window.withdraw()

    def clear(self) -> None:
        self._hide()

    def close(self) -> None:
        if self.window is not None and self.window.winfo_exists():
            self.window.destroy()
        self.window = None
        self.canvas = None
