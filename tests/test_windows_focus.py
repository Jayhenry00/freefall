"""The Windows front-app reader and activation (act/focus_win.py), on a real
desktop: it reads the foreground process, names it, and moves the foreground
to another app, which is what `brain.loop` needs before a keyboard line that
follows a terminal confirmation (issue #236).

Windowing is real here (two Notepads), so the cases that need one skip on
other platforms; no input is synthesized and no window is typed into.
"""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")


def _notepad() -> subprocess.Popen:
    proc = subprocess.Popen(["notepad.exe"])
    deadline = time.monotonic() + 15
    from freefall.act.focus_win import window_of_pid

    while time.monotonic() < deadline:
        if window_of_pid(proc.pid):
            time.sleep(0.3)  # let it paint and take the foreground
            return proc
        time.sleep(0.1)
    proc.kill()
    pytest.skip("notepad.exe did not open a window here")


def test_front_pid_matches_the_foreground_window():
    import ctypes
    from ctypes import wintypes

    from freefall.act.focus_win import WindowsFrontApp, user32

    hwnd = user32.GetForegroundWindow()
    assert hwnd, "no foreground window on this desktop"
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    assert WindowsFrontApp().front_pid() == pid.value


def test_a_started_app_is_named_by_its_executable():
    from freefall.act.focus_win import WindowsFrontApp, exe_path

    front = WindowsFrontApp()
    proc = _notepad()
    try:
        path = exe_path(proc.pid)
        assert path and path.lower().endswith("notepad.exe")
        assert front.bundle_id(proc.pid) == "notepad.exe"
        name = front.app_name(proc.pid)
        # FileDescription ("Notepad", "记事本") or the stem, never empty.
        assert name and name.lower() in {"notepad", "记事本", "notepad.exe".removesuffix(".exe")}
    finally:
        proc.kill()


def _settles_on(front, pid: int, others: set[int], timeout: float = 3.0) -> bool:
    """Wait for `pid` to be frontmost. A desktop that hands the foreground to
    some third app (a notification, a helper window) is not a failure of the
    activation code, so that case is a skip; landing on another window of our
    own is."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        got = front.front_pid()
        if got == pid:
            return True
        if got not in others and got != pid:
            pytest.skip(f"another app ({got}) took the foreground while this test ran")
        time.sleep(0.05)
    return False


def test_an_older_window_is_brought_back_to_the_front():
    from freefall.act.focus import bring_to_front
    from freefall.act.focus_win import WindowsFrontApp

    front = WindowsFrontApp()
    first, second = _notepad(), _notepad()
    both = {first.pid, second.pid}
    try:
        assert bring_to_front(front, first.pid, timeout_s=3.0) in {"already", "activate"}
        assert _settles_on(front, first.pid, both), "the older window did not come forward"
        assert bring_to_front(front, second.pid, timeout_s=3.0) in {"already", "activate"}
        assert _settles_on(front, second.pid, both), "the newer window did not come forward"
    finally:
        first.kill()
        second.kill()


def test_unreadable_targets_fail_soft():
    from freefall.act.focus_win import WindowsFrontApp, window_of_pid

    front = WindowsFrontApp()
    # Pid 0 is the idle process; nothing opens it, so every read declines.
    assert front.bundle_id(0) is None
    assert front.app_name(0) is None
    assert window_of_pid(0) is None
    assert front.activate(0) is False
    assert front.open_app(0) is False


def test_the_brain_gets_the_reader_on_windows():
    from freefall.act.focus import make_front_app
    from freefall.act.focus_win import WindowsFrontApp

    assert isinstance(make_front_app(), WindowsFrontApp)
