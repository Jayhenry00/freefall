"""The Windows desktop app (`freefall desktop`): the parts that decide
something run anywhere; the parts that need a window or a shell run on Windows
and are skipped instead of failing elsewhere.

Nothing here acts: no session is started, no input is posted, and the window
tests are closed again before the next test runs.
"""

from __future__ import annotations

import inspect
import sys
import tkinter as tk
from pathlib import Path

import pytest

from freefall.desktop.app import LogStream
from freefall.desktop.overlay import mark_for

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")


def test_log_stream_splits_lines_and_flushes_the_tail():
    seen: list[str] = []
    stream = LogStream(seen.append)
    stream.write("[ 0.000] one\n[ 0.100] two\n[ 0.2")
    assert seen == ["[ 0.000] one", "[ 0.100] two"]
    stream.write("00] three")
    stream.flush()
    assert seen[-1] == "[ 0.200] three"
    assert stream.write("x") == 1


def test_marks_follow_the_kind_of_event():
    assert mark_for("mouse_down") == "dot"
    assert mark_for("mouse_drag") == "dot"
    assert mark_for("scroll") == "bar"
    assert mark_for("mouse_move") == "ring"


@pytest.mark.parametrize(
    "line,tag",
    [
        ("  REFUSED type line: the target app is not in front", "bad"),
        ("  gate: deny risk=0.90", "bad"),
        ("run failed: OSError: nope", "bad"),
        ('result: done after 1 turn(s), 3 command(s): "ok"', "ok"),
        ("  | turn 1: frame #1 age 12 ms", "dim"),
        ("[  0.078] capture: mss display 1", ""),
    ],
)
def test_log_lines_are_coloured_by_what_they_say(line, tag):
    from freefall.desktop.app import FreefallApp

    assert FreefallApp._tag(line) == tag


def test_run_accepts_the_stream_the_app_needs():
    """The app passes a log stream, a confirmation callback, the companion's
    event hook and its stop button; the run has to keep taking all four."""
    from freefall.cli import _run_async

    params = inspect.signature(_run_async).parameters
    assert {"out_stream", "confirm", "on_event", "stop_event"} <= set(params)


@windows_only
def test_the_desktop_command_exists_on_windows():
    from freefall import cli

    args = cli.build_parser().parse_args(["desktop"])
    assert args.cmd == "desktop" and args.func is cli.cmd_desktop
    assert cli.build_parser().parse_args(["desktop", "--demo"]).demo is True


def test_the_desktop_command_says_where_it_runs():
    """Off Windows the app refuses in plain words instead of failing on an
    import; on Windows this test only checks the function is reachable."""
    from freefall.desktop import main

    if sys.platform == "win32":
        assert callable(main)
    else:
        assert main() == 2


@windows_only
def test_a_tray_icon_file_is_written(tmp_path):
    from freefall.desktop.tray import _ensure_icon

    icon = _ensure_icon(tmp_path)
    assert icon is not None
    path = Path(icon)
    assert path.exists() and path.suffix == ".ico" and path.stat().st_size > 1000


@windows_only
def test_the_tray_starts_and_the_shell_takes_its_icon(tmp_path):
    from freefall.desktop.tray import HOTKEYS, Tray

    fired: list[str] = []
    tray = Tray(lambda: fired.append("show"), lambda: fired.append("stop"), lambda: fired.append("quit"), tmp_path).start()
    try:
        assert tray.hwnd
        assert tray.icon_ok  # the shell accepted the icon
        # A developer's machine may already hold every combination; then the
        # tray still works and simply reports no hotkey.
        assert tray.hotkey_ok is False or tray.hotkey_text in {name for name, _mods, _vk in HOTKEYS}
    finally:
        tray.stop()


@windows_only
def test_the_companion_covers_the_virtual_screen_and_takes_no_click():
    from freefall.desktop import overlay

    try:
        root = tk.Tk()
    except tk.TclError as exc:  # no desktop session (a service account, CI)
        pytest.skip(f"no window system: {exc}")
    root.withdraw()
    try:
        companion = overlay.Companion(root)
        companion.show_point(300.0, 200.0, "mouse_down")
        root.update()
        window = companion.window
        assert window is not None and window.winfo_exists()
        assert window.winfo_width() == overlay.virtual_screen()[2]
        style = overlay.user32.GetWindowLongW(overlay.user32.GetParent(window.winfo_id()), overlay.GWL_EXSTYLE)
        assert style & overlay.WS_EX_TRANSPARENT  # clicks go through the layer
        assert style & overlay.WS_EX_NOACTIVATE
        assert companion.canvas.find_withtag("mark")  # the dot is drawn
        companion.clear()
        root.update()
        assert not companion.canvas.find_withtag("mark")
        companion.close()
    finally:
        root.destroy()


@windows_only
def test_running_window_is_zero_or_a_window_handle():
    from freefall.desktop.instance import running_window

    assert isinstance(running_window(), int)


@windows_only
def test_a_second_start_declines_while_the_first_holds_the_mutex(tmp_path):
    """One window per session: the guard is a named mutex, so a second process
    claims False. Nothing is opened here - the first process only holds it."""
    import subprocess

    holder = tmp_path / "hold.py"
    holder.write_text(
        "import time\n"
        "from freefall.desktop.instance import claim\n"
        "print(claim(), flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    first = subprocess.Popen(
        [sys.executable, str(holder)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert first.stdout is not None
        assert first.stdout.readline().strip() == "True"
        second = subprocess.run(
            [sys.executable, "-c", "from freefall.desktop.instance import claim; print(claim())"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert second.stdout.strip() == "False", second.stderr
    finally:
        first.kill()
        first.wait(timeout=30)
