"""The app in front on Windows (ctypes only), the `focus.FrontApp` protocol.

macOS reads LaunchServices (`lsappinfo`); Windows has no such service, so this
reads the foreground window and the process behind it instead:

- `front_pid`: the process that owns the foreground window. A secure desktop
  (UAC, the lock screen) reports the desktop window, whose process is not an
  app the brain can type into; its id is still returned so the guard in
  `brain.loop` refuses rather than guesses.
- `bundle_id`: the executable's file name, lower case ("notepad.exe"). It is
  the identity the adopt guard compares against, and it is readable for every
  process this user can open (None for an elevated one: fails closed).
- `app_name`: the executable's FileDescription ("Notepad"), else its stem.
- `activate`: put that app's top-level window back in front and wait for the
  read-back in `focus.bring_to_front`, which owns the verification.
- `open_app`: last resort, start the executable again (the `open -b` analogue).

Everything fails soft (None or False) so a refused read makes the brain refuse
the keyboard line instead of typing into the wrong window (issue #236).
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_RESTORE = 9
DWMWA_CLOAKED = 14
GW_OWNER = 4
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
except OSError:  # no DWM (Server Core, a session without a compositor)
    dwmapi = None

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.BringWindowToTop.restype = wintypes.BOOL
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wintypes.LONG
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL

kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

if dwmapi is not None:
    dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

MAX_PATH_CHARS = 1024
MAX_NAME_CHARS = 60


def _cloaked(hwnd: int) -> bool:
    """A UWP frame or a window on another virtual desktop: visible to
    EnumWindows, never on screen."""
    if dwmapi is None:
        return False
    value = wintypes.DWORD(0)
    try:
        hr = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
    except OSError:
        return False
    return hr == 0 and value.value != 0


def _has_size(hwnd: int) -> bool:
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    return rect.right > rect.left and rect.bottom > rect.top


def _is_tool_window(hwnd: int) -> bool:
    return bool(user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW)


def window_of_pid(pid: int) -> int | None:
    """The process's top-level window to bring forward: the first visible,
    sized, uncloaked window in z-order, preferring one that is not a tool
    window (a tray popup or a hidden helper) and not owned by another window
    (a dialog belongs to its owner, which comes forward with it)."""
    best: int | None = None
    best_rank = 99

    def collect(hwnd, _lparam):
        nonlocal best, best_rank
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid:
            return True
        if not user32.IsWindowVisible(hwnd) or not _has_size(hwnd) or _cloaked(hwnd):
            return True
        rank = (2 if _is_tool_window(hwnd) else 0) + (1 if user32.GetWindow(hwnd, GW_OWNER) else 0)
        if rank < best_rank:
            best, best_rank = int(hwnd), rank
        return True

    callback = _WNDENUMPROC(collect)
    user32.EnumWindows(callback, 0)
    return best


def exe_path(pid: int) -> str | None:
    """The process's executable, None when it cannot be opened (an elevated
    process): the caller then fails closed."""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(MAX_PATH_CHARS)
        buf = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return buf.value or None
    finally:
        kernel32.CloseHandle(handle)


def _file_description(path: str) -> str | None:
    """The FileDescription from the executable's version resource
    ("Notepad", "Google Chrome"), the closest Windows has to a display name.
    Any failure (no resource, no translation table, a language without one)
    returns None and the caller falls back to the file name."""
    try:
        version = ctypes.WinDLL("version", use_last_error=True)
    except OSError:
        return None
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    version.GetFileVersionInfoW.restype = wintypes.BOOL
    version.VerQueryValueW.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.UINT),
    ]
    version.VerQueryValueW.restype = wintypes.BOOL

    ignored = wintypes.DWORD(0)
    size = version.GetFileVersionInfoSizeW(path, ctypes.byref(ignored))
    if not size:
        return None
    block = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(path, 0, size, block):
        return None

    value = ctypes.c_void_p()
    length = wintypes.UINT(0)
    if not version.VerQueryValueW(block, "\\VarFileInfo\\Translation", ctypes.byref(value), ctypes.byref(length)):
        return None
    if not value.value or length.value < 4:
        return None
    # Every language/code page pair the resource carries, first one first.
    pairs = (wintypes.WORD * (length.value // 2)).from_address(value.value)
    for i in range(0, len(pairs) - 1, 2):
        key = f"\\StringFileInfo\\{pairs[i]:04x}{pairs[i + 1]:04x}\\FileDescription"
        if not version.VerQueryValueW(block, key, ctypes.byref(value), ctypes.byref(length)):
            continue
        if not value.value:
            continue
        text = ctypes.wstring_at(value.value, length.value)
        if text.strip():
            return text.strip()
    return None


def display_name(path: str) -> str | None:
    """A name fit for a prompt: the FileDescription or the file's stem, its
    control characters dropped, at most 60 characters."""
    name = _file_description(path) if path else None
    if not name:
        stem = os.path.splitext(os.path.basename(path or ""))[0]
        name = stem.replace("_", " ").strip()
    if not name:
        return None
    clean = "".join(ch for ch in name if ch.isprintable())[:MAX_NAME_CHARS].strip()
    return clean or None


class WindowsFrontApp:
    def front_pid(self) -> int | None:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value or None

    def activate(self, pid: int) -> bool:
        """Ask the app with this pid to come to the front.

        SetForegroundWindow is refused unless the calling process owns the
        foreground already (the brain was started from the console the user
        is typing in, so it usually does not). Joining the foreground
        thread's input queue for the call lifts that rule; the caller reads
        the front app back and refuses the line if it did not work.
        """
        hwnd = window_of_pid(pid)
        if hwnd is None:
            return False
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        if user32.GetForegroundWindow() == hwnd:
            return True
        foreground = user32.GetForegroundWindow()
        foreground_tid = (
            user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
        )
        ours = kernel32.GetCurrentThreadId()
        attached = bool(foreground_tid) and bool(user32.AttachThreadInput(ours, foreground_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(ours, foreground_tid, False)
        return True

    def bundle_id(self, pid: int) -> str | None:
        path = exe_path(pid)
        if not path:
            return None
        return os.path.basename(path).lower() or None

    def app_name(self, pid: int) -> str | None:
        return display_name(exe_path(pid) or "")

    def open_app(self, pid: int) -> bool:
        """Start the executable again, the way `open -b` reopens an app. It
        is a new process with a new pid, so the read-back in
        `focus.bring_to_front` fails and the line is refused: this only ever
        gets a window back on screen, it never types into another app."""
        path = exe_path(pid)
        if not path or not os.path.isfile(path):
            return False
        try:
            os.startfile(path)  # noqa: S606  (an executable path, never a shell string)
        except OSError:
            return False
        return True
