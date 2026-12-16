"""The tray icon and the global hotkey, on pywin32 (already a Windows
dependency of the brain through mcp).

One hidden window owns both: Shell_NotifyIcon for the icon and its menu,
RegisterHotKey for the first combination another program has not taken (see
`HOTKEYS`), which the app reports so the hint on screen is the truth. Its own
thread runs the message pump, so the window never blocks the UI thread; every
callback it fires must only post to the app's queue (tkinter is
single-threaded).

Anything that fails (no shell, no icon file, a hotkey another program holds)
is logged by the caller and the window keeps working.
"""

from __future__ import annotations

import threading
from pathlib import Path

WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_HOTKEY_ID = 1
MENU_SHOW = 1001
MENU_STOP = 1002
MENU_QUIT = 1003
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20
VK_F9 = 0x78

# The first combination a program has not taken already wins: Ctrl+Alt+Space
# is what the docs say, but input methods and other launchers like it too, so
# the app keeps a couple of neighbours in reserve and reports what it got.
HOTKEYS = (
    ("Ctrl+Alt+Space", MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE),
    ("Ctrl+Shift+Space", MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_SPACE),
    ("Ctrl+Alt+F9", MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_F9),
)


def _ensure_icon(data_dir: Path) -> str | None:
    """A .ico for the tray, from the repository's logo when the checkout has
    it, else drawn once with Pillow (already a dependency). Cached under the
    data directory."""
    target = data_dir / "freefall-tray.ico"
    try:
        if target.exists():
            return str(target)
        data_dir.mkdir(parents=True, exist_ok=True)
        from PIL import Image, ImageDraw

        for candidate in (
            Path(__file__).resolve().parents[3] / "assets" / "freefall-logo-light.png",
            Path(__file__).resolve().parents[3] / "docs" / "assets" / "freefall-logo-light.png",
        ):
            if candidate.exists():
                Image.open(candidate).convert("RGBA").save(
                    target, sizes=[(16, 16), (32, 32), (48, 48), (256, 256)]
                )
                return str(target)
        size = 64
        icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(icon)
        draw.rounded_rectangle((2, 2, size - 2, size - 2), radius=14, fill=(17, 19, 24, 255))
        draw.polygon(
            [(size * 0.34, size * 0.2), (size * 0.78, size * 0.2), (size * 0.78, size * 0.34), (size * 0.5, size * 0.34),
             (size * 0.5, size * 0.48), (size * 0.72, size * 0.48), (size * 0.72, size * 0.62), (size * 0.5, size * 0.62),
             (size * 0.5, size * 0.8), (size * 0.34, size * 0.8)],
            fill=(91, 140, 255, 255),
        )
        icon.save(target, sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
        return str(target)
    except Exception:
        return None


class Tray:
    def __init__(self, on_show, on_stop, on_quit, data_dir: Path, tip: str = "Freefall") -> None:
        self.on_show = on_show
        self.on_stop = on_stop
        self.on_quit = on_quit
        self.data_dir = Path(data_dir)
        self.tip = tip
        self.hwnd: int | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self.error: str | None = None
        self.icon_ok = False
        self.hotkey_ok = False
        self.hotkey_error: str | None = None
        self.hotkey_text = ""

    # ------------------------------------------------------------------- setup
    def _create(self) -> None:
        import win32con
        import win32gui

        message_map = {WM_TRAY: self._on_tray, win32con.WM_HOTKEY: self._on_hotkey, win32con.WM_DESTROY: self._on_destroy}
        wc = win32gui.WNDCLASS()
        wc.hInstance = win32gui.GetModuleHandle(None)
        wc.lpszClassName = "FreefallTrayWindow"
        wc.lpfnWndProc = message_map
        class_atom = win32gui.RegisterClass(wc)
        self.hwnd = win32gui.CreateWindow(
            class_atom, "Freefall", win32con.WS_OVERLAPPED, 0, 0, 0, 0, 0, 0, wc.hInstance, None
        )
        icon_path = _ensure_icon(self.data_dir)
        if icon_path:
            hicon = win32gui.LoadImage(0, icon_path, win32con.IMAGE_ICON, 0, 0, win32con.LR_LOADFROMFILE)
        else:
            hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        self.hicon = hicon
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        # pywin32 answers None when the shell took the icon and False when it
        # did not, so compare against False instead of trusting truthiness.
        self.icon_ok = win32gui.Shell_NotifyIcon(
            win32gui.NIM_ADD, (self.hwnd, 0, flags, WM_TRAY, hicon, self.tip)
        ) is not False
        failures: list[str] = []
        try:
            for name, modifiers, vk in HOTKEYS:
                try:
                    win32gui.RegisterHotKey(self.hwnd, WM_HOTKEY_ID, modifiers, vk)
                except Exception as exc:
                    failures.append(f"{name}（{exc}）")
                    continue
                self.hotkey_ok = True
                self.hotkey_text = name
                break
        except Exception as exc:  # pragma: no cover - defensive
            self.hotkey_ok = False
        self.hotkey_error = "; ".join(failures) if failures else None
        self._ready.set()

    # --------------------------------------------------------------- callbacks
    # pywin32 rejects a handler that returns None: every window procedure has
    # to answer with an int, so each of these ends in `return 0`.
    def _on_tray(self, hwnd, msg, wparam, lparam) -> int:
        import win32con
        import win32gui

        if lparam == win32con.WM_RBUTTONUP:
            menu = win32gui.CreatePopupMenu()
            win32gui.AppendMenu(menu, win32con.MF_STRING, MENU_SHOW, "显示窗口")
            win32gui.AppendMenu(menu, win32con.MF_STRING, MENU_STOP, "停止")
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(menu, win32con.MF_STRING, MENU_QUIT, "退出")
            pos = win32gui.GetCursorPos()
            win32gui.SetForegroundWindow(hwnd)
            choice = win32gui.TrackPopupMenu(
                menu, win32con.TPM_LEFTALIGN | win32con.TPM_RETURNCMD | win32con.TPM_NONOTIFY, pos[0], pos[1], 0, hwnd, None
            )
            win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
            if choice == MENU_SHOW:
                self.on_show()
            elif choice == MENU_STOP:
                self.on_stop()
            elif choice == MENU_QUIT:
                self.on_quit()
        elif lparam == win32con.WM_LBUTTONDBLCLK:
            self.on_show()
        return 0

    def _on_hotkey(self, hwnd, msg, wparam, lparam) -> int:
        if wparam == WM_HOTKEY_ID:
            self.on_show()
        return 0

    def _on_destroy(self, hwnd, msg, wparam, lparam) -> int:
        import win32gui

        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (hwnd, 0))
        except Exception:
            pass
        win32gui.PostQuitMessage(0)
        return 0

    # ------------------------------------------------------------------ thread
    def _run(self) -> None:
        import win32gui

        try:
            self._create()
            win32gui.PumpMessages()
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            self._ready.set()

    def start(self) -> "Tray":
        self._thread = threading.Thread(target=self._run, name="freefall-tray", daemon=True)
        self._thread.start()
        self._ready.wait(3.0)
        if self.error:
            raise RuntimeError(self.error)
        return self

    def stop(self) -> None:
        import win32con
        import win32gui

        if self.hwnd:
            try:
                if self.hotkey_ok:
                    win32gui.UnregisterHotKey(self.hwnd, WM_HOTKEY_ID)
            except Exception:
                pass
            try:
                win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass
            self.hwnd = None
