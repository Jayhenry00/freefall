"""The Freefall uninstaller, installed as Uninstall.exe.

Settings > Apps > Freefall runs this, and so does the shortcut that mentions
it. It removes the shortcuts, the "Apps" entry and finally the program folder
itself - a running .exe cannot delete the folder it lives in, so the last step
is handed to a detached cmd that waits for this process to exit.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

try:
    from _setup_version import VERSION as APP_VERSION
except Exception:
    APP_VERSION = ""

APP_NAME = "Freefall"
APP_ID = "Freefall"
EXE_NAME = "Freefall.exe"

CREATE_NO_WINDOW = 0x08000000

def install_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _shell():
    import pythoncom
    from win32com.client import Dispatch

    pythoncom.CoInitialize()
    return Dispatch("WScript.Shell")


def special_folder(name: str) -> Path:
    return Path(_shell().SpecialFolders(name))


def remove_shortcuts() -> None:
    for folder in ("Programs", "Desktop"):
        try:
            base = special_folder(folder)
        except Exception:
            continue
        try:
            (base / f"{APP_NAME}.lnk").unlink(missing_ok=True)
            shutil.rmtree(base / APP_NAME, ignore_errors=True)
        except OSError:
            pass


def remove_registry_entry() -> None:
    import winreg

    path = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}"
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    except FileNotFoundError:
        pass


def clear_cache() -> None:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        shutil.rmtree(Path(local) / APP_NAME, ignore_errors=True)


def schedule_removal(target: Path) -> None:
    """Delete the folder once this process is gone.

    A running .exe keeps a lock on its own file, so a `rmdir` from this process
    would leave `Uninstall.exe` behind in an otherwise empty folder. The batch
    file waits for the lock to go away and retries, then deletes itself.
    """
    if not (target / EXE_NAME).exists():
        # Not an install folder (running from a checkout): nothing to delete.
        return
    temp = Path(os.environ.get("TEMP") or ".")
    batch = temp / f"freefall-remove-{os.getpid()}.cmd"
    batch.write_text(
        "@echo off\r\n"
        "ping -n 3 127.0.0.1 >nul\r\n"
        f':retry\r\nrmdir /s /q "{target}" 2>nul\r\n'
        f'if exist "{target}" (ping -n 2 127.0.0.1 >nul & goto retry)\r\n'
        'del /f /q "%~f0"\r\n',
        encoding="mbcs",
    )
    subprocess.Popen(
        ["cmd", "/c", str(batch)],
        creationflags=CREATE_NO_WINDOW,
        cwd=str(temp),
        close_fds=True,
    )


def uninstall(target: Path) -> None:
    remove_shortcuts()
    remove_registry_entry()
    clear_cache()
    schedule_removal(target)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    target = install_dir()

    if "--quiet-uninstall" in argv:  # used by the build check
        uninstall(target)
        print(f"removed {target}")
        return 0

    root = tk.Tk()
    root.title(f"卸载 {APP_NAME}")
    root.resizable(False, False)

    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)
    ttk.Label(
        frame,
        text=f"卸载 {APP_NAME} {APP_VERSION}".strip(),
        font=("Segoe UI", 15, "bold"),
    ).pack(anchor="w")
    status = ttk.Label(
        frame,
        text=f"将删除程序文件 {target}",
        justify="left",
    )
    status.pack(anchor="w", pady=(10, 6))
    ttk.Label(
        frame,
        text="开始菜单与桌面快捷方式、“应用和功能”中的条目也会一并清除。\n"
        "你自己创建的运行记录（runs 目录）不会被删除。",
        justify="left",
        foreground="#444",
    ).pack(anchor="w", pady=(0, 16))

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x")
    remove_button = ttk.Button(buttons, text="卸载")
    remove_button.pack(side="right")
    close_button = ttk.Button(buttons, text="取消", command=root.destroy)
    close_button.pack(side="right", padx=(0, 8))

    def work() -> None:
        try:
            uninstall(target)
        except Exception as exc:  # noqa: BLE001 - the window reports everything
            status.configure(text=f"卸载失败：{exc}")
            messagebox.showerror("卸载失败", str(exc))
            return
        remove_button.state(["disabled"])
        close_button.configure(text="关闭")
        status.configure(text="已卸载，程序文件正在被删除。")

    remove_button.configure(command=work)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
