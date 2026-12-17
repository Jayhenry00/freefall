"""The Freefall installer for Windows.

`scripts/build_win.ps1 -Installer` freezes this with the built program in a zip
next to it, so the result is one file: double-click, press 安装, done. It

  * copies the program to %LOCALAPPDATA%\\Programs\\Freefall (no admin rights:
    nothing is written outside the user's profile),
  * adds a Start Menu entry and a desktop shortcut,
  * adds Freefall to Settings > Apps, pointing at the Uninstall.exe it installs.

A portable copy needs none of this: run Freefall.exe straight from the folder.
Pass `--target <dir>` to install somewhere else (used by the build check).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import zipfile
from pathlib import Path
from tkinter import messagebox, ttk

try:  # written by scripts/build_win.ps1 so the two can never drift apart
    from _setup_version import VERSION as APP_VERSION
except Exception:  # running from a source checkout
    APP_VERSION = "0.0.0"

APP_NAME = "Freefall"
APP_ID = "Freefall"  # the key under Uninstall; keep stable across versions
PUBLISHER = "Freefall contributors"
EXE_NAME = "Freefall.exe"
UNINSTALL_NAME = "Uninstall.exe"
PROGRESS_STEPS = 6


def default_target() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Programs" / APP_NAME


def payload_path() -> Path:
    here = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return here / "payload.zip"


def _run(args: list[str]) -> int:
    try:
        return subprocess.run(
            args, capture_output=True, creationflags=0x08000000
        ).returncode
    except OSError:
        return 1


def stop_running_app() -> None:
    """An upgrade cannot overwrite files that are in use."""
    for name in (EXE_NAME, "Freefall-0.2.0.exe", "Freefall.exe"):
        _run(["taskkill", "/F", "/IM", name])


def _shell():
    import pythoncom
    from win32com.client import Dispatch

    pythoncom.CoInitialize()
    return Dispatch("WScript.Shell")


def make_shortcut(
    link: Path, target: Path, workdir: Path, description: str = ""
) -> None:
    shell = _shell()
    shortcut = shell.CreateShortcut(str(link))
    shortcut.TargetPath = str(target)
    shortcut.WorkingDirectory = str(workdir)
    shortcut.IconLocation = f"{target},0"
    if description:
        shortcut.Description = description
    shortcut.Save()


def special_folder(name: str) -> Path:
    # "Desktop" and "Programs" (Start Menu) both follow a OneDrive redirect,
    # which %USERPROFILE% does not.
    return Path(_shell().SpecialFolders(name))


def uninstall_key(create: bool = False):
    import winreg

    root = winreg.HKEY_CURRENT_USER
    path = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}"
    if create:
        return winreg.CreateKey(root, path)
    return winreg.OpenKey(root, path)


def register_uninstall(target: Path) -> None:
    import winreg

    exe = target / EXE_NAME
    uninstaller = target / UNINSTALL_NAME
    values = [
        ("DisplayName", f"{APP_NAME} {APP_VERSION}"),
        ("DisplayVersion", APP_VERSION),
        ("Publisher", PUBLISHER),
        ("DisplayIcon", f"{exe},0"),
        ("InstallLocation", str(target)),
    ]
    if exe.exists():
        values.append(("EstimatedSize", _dir_size_kb(target)))
    with uninstall_key(create=True) as key:
        for name, value in values:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, str(value))
        # Registry strings are quoted so a path with spaces still runs.
        command = f'"{uninstaller}"' if uninstaller.exists() else ""
        if command:
            winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, command)
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)


def _dir_size_kb(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return max(1, total // 1024)


def remove_shortcuts() -> None:
    try:
        desktop = special_folder("Desktop") / f"{APP_NAME}.lnk"
        desktop.unlink(missing_ok=True)
    except Exception:
        pass
    try:
        (special_folder("Programs") / f"{APP_NAME}.lnk").unlink(missing_ok=True)
        shutil.rmtree(special_folder("Programs") / APP_NAME, ignore_errors=True)
    except Exception:
        pass


def clear_cache() -> None:
    """The UI Automation typelib cache: regenerated on the next run."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        shutil.rmtree(Path(local) / APP_NAME, ignore_errors=True)


def install(target: Path, progress=lambda step, text: None) -> None:
    """Copy the program, then point the shell at it. Raises on failure."""
    archive = payload_path()
    if not archive.is_file():
        raise FileNotFoundError(f"安装包不完整，缺少 {archive.name}")

    progress(0, "正在关闭已运行的 Freefall…")
    stop_running_app()

    staging = target.with_name(target.name + ".new")
    progress(1, f"正在准备 {target} …")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)

    progress(2, "正在展开程序文件…")
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(staging)

    progress(3, "正在替换旧版本…")
    if target.exists():
        # Only wipe a folder that is ours: an unrelated folder at this path
        # must not be deleted because of a bad --target.
        if not (target / EXE_NAME).exists() and any(target.iterdir()):
            shutil.rmtree(staging, ignore_errors=True)
            raise FileExistsError(f"{target} 已存在且不是 Freefall，请换一个目录")
        shutil.rmtree(target, ignore_errors=True)
    staging.rename(target)

    progress(4, "正在创建快捷方式…")
    exe = target / EXE_NAME
    make_shortcut(
        special_folder("Programs") / f"{APP_NAME}.lnk", exe, target, APP_NAME
    )
    make_shortcut(
        special_folder("Desktop") / f"{APP_NAME}.lnk", exe, target, APP_NAME
    )

    progress(5, "正在登记到“应用和功能”…")
    register_uninstall(target)
    progress(PROGRESS_STEPS, "安装完成")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    target = default_target()
    if "--target" in argv:
        target = Path(argv[argv.index("--target") + 1]).resolve()

    root = tk.Tk()
    root.title(f"安装 {APP_NAME} {APP_VERSION}")
    root.resizable(False, False)
    try:
        root.iconbitmap(str(Path(getattr(sys, "_MEIPASS", ".")) / "freefall.ico"))
    except Exception:
        pass

    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)
    ttk.Label(
        frame, text=f"{APP_NAME} {APP_VERSION}", font=("Segoe UI", 15, "bold")
    ).pack(anchor="w")
    ttk.Label(
        frame,
        text="Windows 上的语音与屏幕 computer-use agent。\n"
        f"将安装到：{target}\n"
        "只写入当前用户，不需要管理员权限。",
        justify="left",
    ).pack(anchor="w", pady=(10, 16))

    bar = ttk.Progressbar(frame, length=380, maximum=PROGRESS_STEPS, mode="determinate")
    bar.pack(fill="x")
    status = ttk.Label(frame, text="准备就绪", foreground="#444")
    status.pack(anchor="w", pady=(6, 14))

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x")
    install_button = ttk.Button(buttons, text="安装")
    install_button.pack(side="right")
    close_button = ttk.Button(buttons, text="关闭", command=root.destroy)
    close_button.pack(side="right", padx=(0, 8))
    launch_button = ttk.Button(buttons, text=f"启动 {APP_NAME}")
    launch_button.pack(side="left")
    launch_button.state(["disabled"])
    open_button = ttk.Button(buttons, text="打开安装目录")
    open_button.state(["disabled"])

    def say(step: int, text: str) -> None:
        bar["value"] = step
        status.configure(text=text, foreground="#444")

    def fail(exc: Exception) -> None:
        status.configure(text=f"安装失败：{exc}", foreground="#b00020")
        install_button.state(["!disabled"])
        messagebox.showerror("安装失败", str(exc))

    def work() -> None:
        try:
            install(target, say)
        except Exception as exc:  # noqa: BLE001 - the window reports everything
            root.after(0, lambda e=exc: fail(e))
            return
        root.after(0, done)

    def done() -> None:
        install_button.state(["disabled"])
        launch_button.state(["!disabled"])
        open_button.state(["!disabled"])
        status.configure(text=f"安装完成：{target}", foreground="#1a7f37")

    def launch() -> None:
        subprocess.Popen(
            [str(target / EXE_NAME)], cwd=str(target), creationflags=0x08000000
        )

    def open_folder() -> None:
        os.startfile(str(target))  # noqa: S606 - opening our own folder

    install_button.configure(
        command=lambda: (
            install_button.state(["disabled"]),
            threading.Thread(target=work, daemon=True).start(),
        )
    )
    launch_button.configure(command=launch)
    open_button.configure(command=open_folder)

    if "--quiet-install" in argv:  # used by the build check
        install(target, lambda step, text: print(text, flush=True))
        root.destroy()
        return 0

    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
