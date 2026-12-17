# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the single-file desktop app (scripts/build_win.ps1 runs it).

`dist\Freefall-<version>.exe` is one file with no install: double-click it and
the app window opens. It unpacks itself under %TEMP% on each start (a few
seconds), so the folder build (freefall.spec) is what the installer ships; this
file is for trying Freefall without installing anything.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent.parent  # scripts/windows -> the repo root
SRC = ROOT / "src"
ICON = Path(SPECPATH) / "freefall.ico"

datas = collect_data_files("freefall", includes=["*.json"])
datas.append((str(ROOT / "protocol" / "freefall-protocol.v1.json"), "protocol"))

# collect_submodules("freefall"): providers/, decide/ and live/ load their module
# by name at runtime, so PyInstaller has to be told about them explicitly.
hidden = collect_submodules("comtypes") + collect_submodules("freefall") + ["win32timezone", "pywintypes"]

a = Analysis(
    [str(Path(SPECPATH) / "freefall_desktop.py")],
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

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Freefall",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON) if ICON.is_file() else None,
)
