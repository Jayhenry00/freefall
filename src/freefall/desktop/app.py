"""The Windows desktop app: tray icon, a task window and the on-screen
companion, driving the same brain and safety gate as `freefall run`.

`python -m freefall desktop` (or `freefall desktop`) starts it. The brain runs
in a worker thread through `cli._run_async`, so a run is exactly the run the
command line makes: same capture, same gate, same executor, same Esc-twice
stop. What the app adds is the front end: a task box, a mode switch, a live
log, a confirmation dialog, a Stop button, the tray, a global hotkey, and a
ring drawn where the run is about to act.

Nothing here acts on its own: a run starts only when the user submits a task,
and live mode asks again before the first line.
"""

from __future__ import annotations

import asyncio
import copy
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from .. import __version__
from ..cli import _config_from_args, build_parser
from ..config import split_spec

BG = "#111318"
PANEL = "#191c23"
INK = "#e8eaf0"
MUTED = "#8b93a7"
ACCENT = "#5b8cff"
DANGER = "#ff6b6b"
OK = "#4ade80"
UI_FONT = ("Microsoft YaHei UI", 10)
TITLE_FONT = ("Microsoft YaHei UI", 15, "bold")
MONO_FONT = ("Cascadia Mono", 10)

HOTKEY_NAME = "Ctrl+Alt+Space"
ESC_HELP = "Esc 连按两次随时停止"
CONFIRM_TIMEOUT_S = 60.0


class LogStream:
    """A TextIO the run writes its log lines into, line by line, so the
    printer's timestamps survive and the window never blocks the brain."""

    def __init__(self, sink) -> None:
        self.sink = sink
        self._pending = ""

    def write(self, text: str) -> int:
        self._pending += text
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            self.sink(line)
        return len(text)

    def flush(self) -> None:
        if self._pending:
            self.sink(self._pending)
            self._pending = ""


class FreefallApp:
    def __init__(self, args, cfg, autostart_demo: bool = False) -> None:
        self.base_args = args
        self.cfg = cfg
        self.root = tk.Tk()
        self.root.title(f"Freefall {__version__}")
        self.root.geometry("940x660")
        self.root.minsize(720, 520)
        self.root.configure(bg=BG)
        self.events: queue.Queue = queue.Queue()
        self.thread: threading.Thread | None = None
        self.stop_event: threading.Event | None = None
        self.pending_confirm: dict | None = None
        self.tray = None
        self._build()
        self.root.after(60, self._drain)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._start_tray()
        self.task.focus_set()
        if autostart_demo:
            self.root.after(700, self._demo)

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        from .overlay import Companion

        self.companion = Companion(self.root)

        head = tk.Frame(self.root, bg=BG, padx=18, pady=14)
        head.pack(fill="x")
        tk.Label(head, text="Freefall", font=TITLE_FONT, fg=INK, bg=BG).pack(side="left")
        tk.Label(head, text="Windows", font=UI_FONT, fg=MUTED, bg=BG).pack(side="left", padx=(8, 0), pady=(6, 0))
        self.status = tk.Label(head, text="就绪", font=UI_FONT, fg=MUTED, bg=BG)
        self.status.pack(side="right", pady=(4, 0))

        modes = tk.Frame(self.root, bg=PANEL, padx=14, pady=10)
        modes.pack(fill="x", padx=18)
        tk.Label(modes, text="模式", font=UI_FONT, fg=MUTED, bg=PANEL).pack(side="left")
        self.mode = tk.StringVar(value="dry-run")
        for value, text in (("dry-run", "演练（只看不动）"), ("live", "实跑（会真的点按）")):
            tk.Radiobutton(
                modes,
                text=text,
                value=value,
                variable=self.mode,
                font=UI_FONT,
                fg=INK,
                bg=PANEL,
                selectcolor=PANEL,
                activebackground=PANEL,
                activeforeground=INK,
                highlightthickness=0,
                bd=0,
            ).pack(side="left", padx=(12, 0))
        self.mode_detail = tk.Label(modes, text="", font=UI_FONT, fg=MUTED, bg=PANEL)
        self.mode_detail.pack(side="right")
        self.mode.trace_add("write", lambda *_: self._update_mode_detail())

        entry_row = tk.Frame(self.root, bg=BG, padx=18, pady=12)
        entry_row.pack(fill="x")
        self.task = tk.Entry(
            entry_row,
            font=("Microsoft YaHei UI", 11),
            bg=PANEL,
            fg=INK,
            insertbackground=INK,
            relief="flat",
            highlightthickness=1,
            highlightbackground="#2a2f3a",
            highlightcolor=ACCENT,
        )
        self.task.pack(side="left", fill="x", expand=True, ipady=8, padx=(0, 10))
        self.task.bind("<Return>", lambda _e: self._run())
        self.run_button = tk.Button(
            entry_row,
            text="执行",
            font=UI_FONT,
            bg=ACCENT,
            fg="#0b1020",
            activebackground="#7aa2ff",
            relief="flat",
            padx=18,
            pady=7,
            command=self._run,
        )
        self.run_button.pack(side="left")
        self.stop_button = tk.Button(
            entry_row,
            text="停止",
            font=UI_FONT,
            bg=PANEL,
            fg=DANGER,
            activebackground="#2a2f3a",
            activeforeground=DANGER,
            relief="flat",
            padx=14,
            pady=7,
            state="disabled",
            command=self._stop,
        )
        self.stop_button.pack(side="left", padx=(8, 0))

        quick = tk.Frame(self.root, bg=BG, padx=18)
        quick.pack(fill="x")
        self.demo_button = tk.Button(
            quick,
            text="离线演示（不需要 Key）",
            font=UI_FONT,
            bg=PANEL,
            fg=INK,
            activebackground="#2a2f3a",
            activeforeground=INK,
            relief="flat",
            padx=12,
            pady=5,
            command=self._demo,
        )
        self.demo_button.pack(side="left")
        self.hotkey_label = tk.Label(quick, text=ESC_HELP, font=UI_FONT, fg=MUTED, bg=BG)
        self.hotkey_label.pack(side="right")

        log_frame = tk.Frame(self.root, bg=PANEL, padx=2, pady=2)
        log_frame.pack(fill="both", expand=True, padx=18, pady=(12, 8))
        self.log = tk.Text(
            log_frame,
            bg=PANEL,
            fg=INK,
            insertbackground=INK,
            font=MONO_FONT,
            relief="flat",
            wrap="word",
            padx=10,
            pady=8,
            state="disabled",
        )
        scroll = tk.Scrollbar(log_frame, command=self.log.yview, bg=PANEL, troughcolor=PANEL, bd=0)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        for tag, color in (("dim", MUTED), ("ok", OK), ("bad", DANGER), ("accent", ACCENT)):
            self.log.tag_configure(tag, foreground=color)

        footer = tk.Frame(self.root, bg=BG, padx=18, pady=6)
        footer.pack(fill="x")
        tk.Label(footer, text="实跑前会再问一次；点按与输入都可以用 Esc 两次打断。", font=UI_FONT, fg=MUTED, bg=BG).pack(
            side="left"
        )
        tk.Button(
            footer,
            text="打开运行日志",
            font=UI_FONT,
            bg=BG,
            fg=MUTED,
            activebackground=BG,
            activeforeground=INK,
            relief="flat",
            command=self._open_runs,
        ).pack(side="right")
        self._update_mode_detail()
        self._write(f"Freefall {__version__} · Windows 桌面版", "accent")
        self._write(f"模型：{self.cfg.provider}  判定：{self.cfg.decider}", "dim")
        self._write("输入任务后回车。先演练一遍，看清它打算做什么，再切实跑。", "dim")

    def _update_mode_detail(self) -> None:
        if self.mode.get() == "live":
            self.mode_detail.configure(text="会移动鼠标并输入", fg=DANGER)
        else:
            self.mode_detail.configure(text="只截图与规划，不注入", fg=MUTED)

    # -------------------------------------------------------------------- log
    def _write(self, text: str, tag: str = "") -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _post(self, kind: str, payload=None) -> None:
        self.events.put((kind, payload))

    def _drain(self) -> None:
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                text, tag = payload
                self._write(text, tag)
                if "REFUSED" in text or "gate: deny" in text:
                    self.companion.flash("deny")
            elif kind == "point":
                x, y, how = payload
                self.companion.show_point(x, y, how)
            elif kind == "status":
                text, color = payload
                self.status.configure(text=text, fg=color)
            elif kind == "finished":
                self._finished(payload)
            elif kind == "show":
                self._show_window()
            elif kind == "stop":
                self._show_window()
                self._stop()
            elif kind == "quit":
                self._on_close()
                return  # the window may be gone; do not reschedule
            elif kind == "confirm":
                self._show_confirm(payload)
        self.root.after(60, self._drain)

    # -------------------------------------------------------------------- run
    def _args_for(self, task: str, live: bool, provider: str | None = None):
        args = copy.copy(self.base_args)
        args.text = task
        args.voice = False
        args.voice_file = None
        args.live = live
        args.quiet = False
        if provider is not None:
            args.provider = provider
        return args

    def _run(self) -> None:
        if self.thread is not None:
            return
        task = self.task.get().strip()
        if not task:
            messagebox.showinfo("Freefall", "先在输入框里写一句要它做的事。")
            return
        live = self.mode.get() == "live"
        if live and not self._confirm_live():
            return
        args = self._args_for(task, live)
        self._start(args, task)

    def _demo(self) -> None:
        if self.thread is not None:
            return
        self.mode.set("dry-run")
        self.task.delete(0, "end")
        self.task.insert(0, "演示：找一下我屏幕上的搜索框")
        args = self._args_for(self.task.get(), live=False, provider="fake:demo")
        self._start(args, self.task.get())

    def _confirm_live(self) -> bool:
        self.root.lift()
        return messagebox.askyesno(
            "实跑",
            "实跑会移动鼠标、在窗口里输入。\n\n"
            "Esc 连按两次随时停止，停止按钮同等作用。\n"
            "发消息、删除、付款、输入密码这类动作前，还会再单独问一次。\n\n开始吗？",
            icon="warning",
        )

    def _start(self, args, task: str) -> None:
        cfg = _config_from_args(args)
        if args.live and split_spec(cfg.provider)[0] == "fake":
            self._write("演练模型（fake）只能演练，不能实跑。选一个真实模型再试。", "bad")
            return
        cfg.dry_run = not args.live
        self.stop_event = threading.Event()
        self.cfg = cfg
        self.run_button.configure(state="disabled")
        self.demo_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self._post("status", ("运行中", ACCENT))
        self._write("", "")
        self._write(f"任务：{task}", "accent")
        self.thread = threading.Thread(target=self._worker, args=(args, cfg), name="freefall-app-run", daemon=True)
        self.thread.start()

    def _worker(self, args, cfg) -> None:
        from ..cli import _run_async

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        code = 1
        try:
            code = loop.run_until_complete(
                _run_async(
                    args,
                    cfg,
                    out_stream=LogStream(lambda line: self._post("log", (line, self._tag(line)))),
                    confirm=self._confirm_from_run,
                    on_event=self._on_os_event,
                    stop_event=self.stop_event,
                )
            )
        except Exception as exc:  # a run that raises still ends the run
            self._post("log", (f"运行失败：{type(exc).__name__}: {exc}", "bad"))
            code = 1
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            self._post("finished", code)

    @staticmethod
    def _tag(line: str) -> str:
        low = line.lower()
        if "refused" in low or "deny" in low or "error" in low or "fail" in low:
            return "bad"
        if "result:" in low or "done" in low:
            return "ok"
        if line.startswith("  |") or line.startswith("    ") or line.startswith("---"):
            return "dim"
        return ""

    def _finished(self, code: int) -> None:
        self.thread = None
        self.stop_event = None
        self.run_button.configure(state="normal")
        self.demo_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        if code == 0:
            self._post("status", ("完成", OK))
            self._write("完成。", "ok")
        else:
            self._post("status", ("结束后有错误", DANGER))
        self.companion.clear()

    def _stop(self) -> None:
        if self.stop_event is not None:
            self.stop_event.set()
            self._write("已请求停止（等同 Esc 两次）。", "bad")
        if self.pending_confirm is not None:
            self._answer_confirm(False)

    # ------------------------------------------------------------ confirmation
    def _confirm_from_run(self, cmd, verdict):
        """The gate's prompt, as the dialog the window shows instead of the
        terminal. Same contract as safety.terminal_confirm: a closed dialog,
        a timeout or an exception means no."""

        async def ask():
            return await asyncio.to_thread(self._ask_blocking, cmd, verdict)

        return ask()

    def _ask_blocking(self, cmd, verdict) -> bool:
        done = threading.Event()
        box = {"answer": False}
        self._post("confirm", {"cmd": cmd, "verdict": verdict, "done": done, "box": box})
        if not done.wait(CONFIRM_TIMEOUT_S):
            self._post("log", ("确认超时，按“不做”处理。", "dim"))
            return False
        return box["answer"]

    def _show_confirm(self, payload) -> None:
        cmd, verdict = payload["cmd"], payload["verdict"]
        self.pending_confirm = payload
        self.root.lift()
        self.root.attributes("-topmost", True)
        try:
            answer = messagebox.askyesno("Freefall 需要确认", f"{cmd.raw}\n\n{verdict.reason}\n\n执行这一步吗？")
        finally:
            self.root.attributes("-topmost", False)
            self.pending_confirm = None
        payload["box"]["answer"] = bool(answer)
        payload["done"].set()

    def _answer_confirm(self, answer: bool) -> None:
        payload = self.pending_confirm
        if payload is not None:
            payload["box"]["answer"] = answer
            payload["done"].set()

    # ---------------------------------------------------------------- companion
    def _on_os_event(self, event) -> None:
        if event.kind in {"mouse_move", "mouse_down", "mouse_drag", "scroll"} and event.x is not None:
            self._post("point", (event.x, event.y, event.kind))

    # --------------------------------------------------------------------- tray
    def _start_tray(self) -> None:
        from .tray import Tray

        try:
            self.tray = Tray(
                on_show=lambda: self._post("show", None),
                on_stop=lambda: self._post("stop", None),
                on_quit=lambda: self._post("quit", None),
                data_dir=Path(self.cfg.data_dir),
            ).start()
        except Exception as exc:  # no tray is not a reason to refuse to start
            self.tray = None
            self._write(f"托盘图标不可用（{type(exc).__name__}: {exc}），窗口仍然可用。", "dim")
        self._show_hotkey()

    def _show_hotkey(self) -> None:
        """The hint on screen has to name the combination that actually
        answered RegisterHotKey, not the one the docs promise."""
        tray = self.tray
        if tray is not None and tray.hotkey_ok:
            self.hotkey_label.configure(text=f"{tray.hotkey_text} 唤起窗口；{ESC_HELP}")
            if tray.hotkey_text != HOTKEY_NAME:
                self._write(f"{HOTKEY_NAME} 被别的程序占用，改用 {tray.hotkey_text} 唤起窗口。", "dim")
        else:
            self.hotkey_label.configure(text=ESC_HELP)
            if tray is not None:
                self._write(f"全局热键注册不上（{tray.hotkey_error or '已被占用'}），用托盘图标唤起窗口。", "dim")
        if tray is not None and not tray.icon_ok:
            self._write("托盘图标没能注册（通知区域不可用），窗口和热键照常可用。", "dim")

    def _show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _open_runs(self) -> None:
        import os

        path = Path(self.cfg.runs_dir)
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(path)  # noqa: S606

    def _on_close(self) -> None:
        if self.thread is not None:
            if not messagebox.askyesno("Freefall", "任务还在运行。停止并退出吗？"):
                return
            self._stop()
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.companion.close()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main(demo: bool = False) -> int:
    if sys.platform != "win32":
        print("freefall desktop is the Windows app; on macOS use Freefall.app", file=sys.stderr)
        return 2
    from .._win32 import ensure_dpi_aware

    ensure_dpi_aware()  # physical pixels everywhere, as the executor assumes
    # One window per session: a second start brings the first one forward
    # instead of opening a second window with its own run.
    from .instance import claim

    if not claim():
        return 0
    # The app has no options of its own: it reads the same `run` defaults
    # (provider, decider, capture settings) the command line does.
    run_args = build_parser().parse_args(["run"])
    cfg = _config_from_args(run_args)
    FreefallApp(run_args, cfg, autostart_demo=demo).run()
    return 0
