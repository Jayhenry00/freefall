# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Windows build (scripts/build_win.ps1 runs it).

One folder, two programs: Freefall.exe (the desktop app, no console) and
freefall.exe (the CLI). Both share the same libraries, so the folder is one
COLLECT.

The build machine needs the project's venv (`.venv`) with PyInstaller in it;
nothing here reads the network.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent.parent  # scripts/windows -> the repo root
SRC = ROOT / "src"
ICON = Path(SPECPATH) / "freefall.ico"

# tested_models.json and update_keys.json are package data (pyproject.toml).
datas = collect_data_files("freefall", includes=["*.json"])
# The v1 protocol file the client modes read.
datas.append((str(ROOT / "protocol" / "freefall-protocol.v1.json"), "protocol"))

# comtypes builds its UIA client from a typelib at runtime (act/uia_win.py), so
# the frozen app has to carry the whole package; the generated module itself is
# written under %LOCALAPPDATA%\Freefall\comtypes-gen on first use.
#
# "freefall" too, for the same reason: providers/, decide/ and live/ each pick a
# module with importlib.import_module(f"{__name__}.{name}"), which PyInstaller
# cannot see, so without this every provider ("not available in this build") and
# every decider is missing from the frozen app.
hidden = collect_submodules("comtypes") + collect_submodules("freefall") + [
    "win32timezone",  # pywin32's time helper, imported by name
    "pywintypes",
]

entry_cli = [str(Path(SPECPATH) / "freefall_cli.py")]
entry_app = [str(Path(SPECPATH) / "freefall_desktop.py")]


def analyze(scripts):
    return Analysis(
        scripts,
        pathex=[str(SRC)],
        binaries=[],
        datas=datas,
        hiddenimports=hidden,
        hookspath=[],
        hooksconfig={},
        runtime_hooks=[],
        excludes=["pytest", "tests"],
        noarchive=False,
    )


a_cli = analyze(entry_cli)
pyz_cli = PYZ(a_cli.pure)
exe_cli = EXE(
    pyz_cli,
    a_cli.scripts,
    [],
    exclude_binaries=True,
    # Not "freefall.exe": Windows file names ignore case, so it would be the
    # same file as Freefall.exe and the app would replace the CLI (or the
    # other way round).
    name="freefall-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

a_app = analyze(entry_app)
pyz_app = PYZ(a_app.pure)
exe_app = EXE(
    pyz_app,
    a_app.scripts,
    [],
    exclude_binaries=True,
    name="Freefall",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON) if ICON.is_file() else None,
)

coll = COLLECT(
    exe_cli,
    a_cli.binaries,
    a_cli.datas,
    exe_app,
    a_app.binaries,
    a_app.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Freefall",
)
