"""The installer and the uninstaller (`scripts/windows/setup_app.py`,
`uninstall_app.py`): what they copy, where they point the shell and what they
refuse to overwrite.

The tests swap the payload, the shortcut writer and the registry writer for
recorders, so nothing is installed, no shortcut appears and no key is written on
the machine running them.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "windows"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


@pytest.fixture()
def setup_app():
    import setup_app

    return setup_app


@pytest.fixture()
def uninstall_app():
    import uninstall_app

    return uninstall_app


def _payload(path: Path, files: dict[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


@windows_only
def test_the_payload_has_to_be_inside_the_installer(setup_app, tmp_path, monkeypatch):
    monkeypatch.setattr(setup_app, "payload_path", lambda: tmp_path / "nope.zip")
    target = tmp_path / "app"
    with pytest.raises(FileNotFoundError):
        setup_app.install(target)
    assert not target.exists()


@windows_only
def test_install_copies_the_payload_and_points_the_shell_at_it(
    setup_app, tmp_path, monkeypatch
):
    payload = _payload(
        tmp_path / "payload.zip",
        {"Freefall.exe": "app", "_internal/lib.txt": "lib"},
    )
    calls: dict[str, list] = {"shortcuts": [], "registry": [], "stopped": 0}
    monkeypatch.setattr(setup_app, "payload_path", lambda: payload)
    monkeypatch.setattr(setup_app, "make_shortcut", lambda *a, **k: calls["shortcuts"].append(a))
    monkeypatch.setattr(setup_app, "special_folder", lambda name: tmp_path / name)
    monkeypatch.setattr(setup_app, "register_uninstall", lambda target: calls["registry"].append(target))
    monkeypatch.setattr(setup_app, "stop_running_app", lambda: calls.__setitem__("stopped", calls["stopped"] + 1))

    target = tmp_path / "Programs" / "Freefall"
    steps: list[str] = []
    setup_app.install(target, lambda step, text: steps.append(text))

    assert (target / "Freefall.exe").read_text() == "app"
    assert (target / "_internal" / "lib.txt").read_text() == "lib"
    assert not target.with_name("Freefall.new").exists()  # staging was moved, not left behind
    assert calls["stopped"] == 1
    assert calls["registry"] == [target]
    assert [Path(a[0]).name for a in calls["shortcuts"]] == ["Freefall.lnk", "Freefall.lnk"]
    assert {Path(a[0]).parent.name for a in calls["shortcuts"]} == {"Programs", "Desktop"}
    assert all(a[1] == target / "Freefall.exe" for a in calls["shortcuts"])
    assert steps[0].startswith("正在关闭") and steps[-1] == "安装完成"


@windows_only
def test_an_upgrade_replaces_the_old_folder(setup_app, tmp_path, monkeypatch):
    monkeypatch.setattr(setup_app, "make_shortcut", lambda *a, **k: None)
    monkeypatch.setattr(setup_app, "special_folder", lambda name: tmp_path / name)
    monkeypatch.setattr(setup_app, "register_uninstall", lambda target: None)
    monkeypatch.setattr(setup_app, "stop_running_app", lambda: None)
    target = tmp_path / "Freefall"

    old = _payload(tmp_path / "old.zip", {"Freefall.exe": "v1", "stale.dll": "old"})
    monkeypatch.setattr(setup_app, "payload_path", lambda: old)
    setup_app.install(target)
    assert (target / "stale.dll").exists()

    new = _payload(tmp_path / "new.zip", {"Freefall.exe": "v2"})
    monkeypatch.setattr(setup_app, "payload_path", lambda: new)
    setup_app.install(target)
    assert (target / "Freefall.exe").read_text() == "v2"
    assert not (target / "stale.dll").exists()  # no leftovers from the old build


@windows_only
def test_a_folder_that_is_not_freefall_is_not_wiped(setup_app, tmp_path, monkeypatch):
    monkeypatch.setattr(setup_app, "payload_path", lambda: _payload(tmp_path / "p.zip", {"Freefall.exe": "x"}))
    target = tmp_path / "Freefall"
    target.mkdir()
    keep = target / "someone-elses.txt"
    keep.write_text("important")
    with pytest.raises(FileExistsError):
        setup_app.install(target)
    assert keep.read_text() == "important"


@windows_only
def test_the_default_target_needs_no_admin_rights(setup_app):
    target = setup_app.default_target()
    assert target.name == "Freefall"
    assert str(target).lower().startswith(
        (str(Path.home() / "AppData" / "Local").lower(), "c:\\users")
    )


@windows_only
def test_uninstall_clears_the_entry_and_the_shortcuts_but_not_the_folder_yet(
    uninstall_app, tmp_path, monkeypatch
):
    target = tmp_path / "Freefall"
    target.mkdir()
    (target / "Freefall.exe").write_text("app")
    done: list[str] = []
    monkeypatch.setattr(uninstall_app, "remove_shortcuts", lambda: done.append("shortcuts"))
    monkeypatch.setattr(uninstall_app, "remove_registry_entry", lambda: done.append("registry"))
    monkeypatch.setattr(uninstall_app, "clear_cache", lambda: done.append("cache"))
    monkeypatch.setattr(uninstall_app, "schedule_removal", lambda path: done.append(f"removal {path}"))

    uninstall_app.uninstall(target)
    assert done == ["shortcuts", "registry", "cache", f"removal {target}"]


@windows_only
def test_the_uninstaller_leaves_a_source_checkout_alone(uninstall_app, tmp_path):
    """Run from a checkout there is no Freefall.exe next to the script, and no
    detached rmdir may be scheduled for it."""
    uninstall_app.schedule_removal(tmp_path)  # returns without spawning anything
