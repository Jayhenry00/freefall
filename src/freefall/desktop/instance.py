"""One Freefall window per Windows session.

A named mutex is the lock: the second start sees it, finds the window the first
one owns and brings it to the front, then exits. Without this, double-clicking
the shortcut twice leaves two windows with two independent runs.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

MUTEX_NAME = "Local\\FreefallDesktop"
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9
SW_SHOW = 5

# The mutex has to stay open for as long as this process lives; dropping the
# handle would let the next start believe it is the first.
_handle: int | None = None

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_user32.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
_user32.EnumWindows.restype = wintypes.BOOL
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]


def claim() -> bool:
    """True when this process should open the window.

    False means a Freefall is already up: it was asked to come to the front and
    this process has nothing left to do.
    """
    if sys.platform != "win32":
        return True
    global _handle
    _handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)  # type: ignore[assignment]
    if not _handle:
        return True  # no mutex, no guard: better to open a window than nothing
    if ctypes.get_last_error() != ERROR_ALREADY_EXISTS:
        return True
    _raise_running()
    return False


def _window_titles() -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _lparam):
        length = _user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            _user32.GetWindowTextW(hwnd, buf, length + 1)
            found.append((int(hwnd), buf.value))
        return True

    _user32.EnumWindows(visit, 0)
    return found


def running_window() -> int:
    """The hwnd of a window this app owns ("Freefall <version>"), visible or
    hidden in the tray, or 0."""
    for hwnd, title in _window_titles():
        if title.startswith("Freefall "):
            return hwnd
    return 0


def _raise_running() -> None:
    hwnd = running_window()
    if not hwnd:
        return
    from ..act.focus_win import WindowsFrontApp

    if not _user32.IsWindowVisible(hwnd):
        _user32.ShowWindow(hwnd, SW_SHOW)
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value:
        # Same "join the foreground thread" trick the front-app guard uses:
        # SetForegroundWindow is refused for a process that is not in front.
        WindowsFrontApp().activate(int(pid.value))
