"""UI Automation on Windows: the local stand-in for the Freefall app client.

macOS has a client that reads AX and pushes an element table. On Windows the
CLI is its own client: this module reads the UI Automation tree of the window
in front (plus the menus, dialogs and popups that window's process shows on
top of it) and acts on a control through its patterns. `act/uia.py` turns the
nodes into the table; `ElementStore` in `freefall.elements` holds it, the same
way it holds a client's push.

Three rules, learned from the Rust client (`clients/windows/src/win/ax.rs`):

- one cache request per read (eight properties, one cross-process round trip),
  value read afterwards and for text fields only, never for a password field
  and never for anything under one;
- reads are scoped to the window in front: the desktop root took minutes on
  this machine, one app's window takes tens of milliseconds;
- a slow provider must not stall a turn: every read runs against a deadline
  and returns what it has.

Everything fails soft (None, [] or an error code) so the brain keeps working
from pixels: no UI Automation, an elevated window, a window that closed
between two calls.

All COM objects live in one MTA worker thread. The main thread of the CLI runs
an asyncio loop and never pumps messages, so an STA UIA object there would
hang on the first cross-apartment call; requests cross threads through the
worker's queue instead, and a press waits for its answer (a few tens of ms).
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import queue
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .._win32 import ensure_dpi_aware
from ..elements import ElementStore, parse_table
from . import uia
from .ax import AXElement
from .mapping import Mapping

try:  # imported here, on the caller's thread: see _Worker (thread mode)
    import comtypes
    import comtypes.client
except Exception:  # not installed, or not a Windows host: pixels only
    comtypes = None

IS_WINDOWS = sys.platform == "win32"

# UIA_*PropertyId the one cache request holds. The value (ValuePattern) is
# deliberately not cached: it is read afterwards, for text fields only.
PROPERTY_BOUNDING_RECTANGLE = 30001
PROPERTY_PROCESS_ID = 30002
PROPERTY_CONTROL_TYPE = 30003
PROPERTY_NAME = 30005
PROPERTY_IS_ENABLED = 30010
PROPERTY_AUTOMATION_ID = 30011
PROPERTY_HELP_TEXT = 30013
PROPERTY_IS_PASSWORD = 30019
CACHED_PROPERTIES = (
    PROPERTY_BOUNDING_RECTANGLE,
    PROPERTY_PROCESS_ID,
    PROPERTY_CONTROL_TYPE,
    PROPERTY_NAME,
    PROPERTY_IS_ENABLED,
    PROPERTY_AUTOMATION_ID,
    PROPERTY_HELP_TEXT,
    PROPERTY_IS_PASSWORD,
)

# UIA_*PatternId
PATTERN_INVOKE = 10000
PATTERN_VALUE = 10002
PATTERN_EXPAND_COLLAPSE = 10005
PATTERN_SELECTION_ITEM = 10010
PATTERN_TOGGLE = 10015
PATTERN_LEGACY = 10018

TREE_SCOPE_CHILDREN = 2
TREE_SCOPE_SUBTREE = 7

# What one read may walk, and how long it may take. A browser window is a few
# hundred nodes; a hung provider is what the deadline is for.
MAX_NODES = 1200
MAX_DEPTH = 40
READ_DEADLINE_S = 0.8
# The window in front plus the menus, dialogs and popups its process shows.
MAX_WINDOWS = 6
# A press re-reads the element and walks up to its row or group to match the
# table's role (a click lands on the text inside a button).
MAX_MATCH_DEPTH = 6
# Chrome's vertical tab strip answers ElementFromPoint with the scrollable strip
# itself, not the tab under the point, so a point that lands on a strip of
# controls is searched downwards too. Bounded: a strip holds a few dozen tabs.
MAX_DESCEND_DEPTH = 3
MAX_DESCEND_NODES = 120
# A press the point could not resolve is looked for in the window's own tree,
# the way the table is read. Early exit on the match keeps it to a few nodes.
MAX_FIND_NODES = 400
FIND_BUDGET_S = 1.5
# A strip that is still scrolling looks like a stale target for a moment; one
# retry after this wait turns that into the press the model meant.
STALE_RETRY_S = 0.15

GW_OWNER = 4
DWMWA_CLOAKED = 14

# Window classes whose tree is worth reading on top of the window in front,
# and the layer the table marks them with.
CLASS_LAYERS = {
    "#32768": "menu",  # a Win32 popup menu
    "ComboLBox": "menu",  # an open combo box list
    "#32770": "dialog",  # a dialog box
    "tooltips_class32": "popover",  # a tooltip
}

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM) if IS_WINDOWS else None

if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    except OSError:  # no compositor: every window is uncloaked
        dwmapi = None
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    if dwmapi is not None:
        dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
else:  # imported on a Mac to read the table code: nothing here can run
    user32 = None
    dwmapi = None


@dataclass
class ActionResult:
    """What came of acting on a control.

    click: the control offered no pattern for this action (or refused it), so
    the caller does it with the real pointer at the element's centre, exactly
    as the client falls back. error: a client-side refusal the brain can
    recover from (`stale_target`, `element_disabled`, `ax_focus_failed`).
    """

    ok: bool = True
    error: str = ""
    click: bool = False


# --------------------------------------------------------------------- threads
class _Worker:
    """One MTA thread that owns every UIA object, and the queue into it."""

    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._started = threading.Event()
        self.error = ""
        self._lock = threading.Lock()

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None:
                return not self.error
            self._thread = threading.Thread(target=self._run, name="freefall-uia", daemon=True)
            self._thread.start()
        self._started.wait(5.0)
        return not self.error

    def submit(self, fn: Callable[[], Any], timeout: float = 3.0) -> tuple[bool, Any]:
        """Run `fn` in the worker and wait for it. False when the worker is
        down or `fn` raised (the exception's text is the second value)."""
        if not self.start():
            return False, self.error or "UI Automation unavailable"
        box: dict[str, Any] = {}
        done = threading.Event()
        self._q.put((fn, box, done))
        if not done.wait(max(0.05, timeout)):
            return False, f"UI Automation read timed out after {timeout:g} s"
        if "error" in box:
            return False, box["error"]
        return True, box.get("value")

    def _run(self) -> None:
        try:
            if comtypes is None:
                raise RuntimeError("comtypes is not installed")
            # This thread has no COM apartment yet (comtypes was imported on
            # the caller's), so it can take the multithreaded one. An STA here
            # would need a message pump that a worker thread never runs.
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)

            # GetModule writes the generated module into comtypes/gen first. In
            # the packaged app (PyInstaller, scripts/build_win.ps1) that lives
            # inside a read-only install folder, so it goes under %LOCALAPPDATA%
            # instead. Set here, on the worker, before the first GetModule.
            if getattr(sys, "frozen", False) and comtypes.client.gen_dir is None:
                gen = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Freefall" / "comtypes-gen"
                gen.mkdir(parents=True, exist_ok=True)
                comtypes.client.gen_dir = str(gen)
            from comtypes.client import GetModule

            # The typelib is embedded in this DLL; it is never registered as a
            # type library on a stock Windows, so gencache by GUID fails.
            dll = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "UIAutomationCore.dll")
            self.mod = GetModule(dll if os.path.isfile(dll) else "UIAutomationCore.dll")
            self.client = comtypes.CoCreateInstance(
                self.mod.CUIAutomation._reg_clsid_,
                interface=self.mod.IUIAutomation,
                clsctx=comtypes.CLSCTX_INPROC_SERVER,
            )
            self.cache = self._cache_request()
        except Exception as exc:  # no comtypes, no UIA, a locked-down session
            self.error = f"{type(exc).__name__}: {exc}"
            self._started.set()
            return
        self._started.set()
        while True:
            fn, box, done = self._q.get()
            try:
                box["value"] = fn()
            except BaseException as exc:  # a COM error is the caller's answer
                box["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                done.set()

    def _cache_request(self):
        cache = self.client.CreateCacheRequest()
        for pid in CACHED_PROPERTIES:
            cache.AddProperty(pid)
        cache.TreeScope = TREE_SCOPE_SUBTREE
        return cache


_worker = _Worker()


def available() -> bool:
    """True when UI Automation can be read here (comtypes installed, UIA up)."""
    if not IS_WINDOWS:
        return False
    ok, _ = _worker.submit(lambda: True, timeout=5.0)
    return ok


def unavailable_reason() -> str:
    """Why `available()` said no, for the run log ("pixels only" follows)."""
    if not IS_WINDOWS:
        return "not Windows"
    available()
    return _worker.error or "UI Automation did not answer"


# ----------------------------------------------------------------------- reads
def _cloaked(hwnd: int) -> bool:
    if dwmapi is None:
        return False
    value = wintypes.DWORD(0)
    try:
        hr = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
    except OSError:
        return False
    return hr == 0 and value.value != 0


def _class_name(hwnd: int) -> str:
    if user32 is None:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    try:
        n = user32.GetClassNameW(hwnd, buf, 256)
    except OSError:
        return ""
    return buf.value if n else ""


def _rect(hwnd: int) -> tuple[int, int, int, int]:
    if user32 is None:
        return (0, 0, 0, 0)
    r = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return (0, 0, 0, 0)
    return (int(r.left), int(r.top), int(r.right), int(r.bottom))


def popups(pid: int, front: int) -> list[tuple[int, str]]:
    """The visible, uncloaked top-level windows of this process other than
    `front` whose tree is worth reading: menus, dialogs, tooltips."""
    found: list[tuple[int, str]] = []
    if user32 is None:
        return found

    def collect(hwnd, _lparam):
        hwnd = int(hwnd)
        if hwnd == front or len(found) >= MAX_WINDOWS:
            return True
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid:
            return True
        if not user32.IsWindowVisible(hwnd) or _cloaked(hwnd):
            return True
        left, top, right, bottom = _rect(hwnd)
        if right <= left or bottom <= top:
            return True
        cls = _class_name(hwnd)
        if cls not in CLASS_LAYERS:
            return True
        found.append((hwnd, CLASS_LAYERS[cls]))
        return True

    callback = _WNDENUMPROC(collect)
    user32.EnumWindows(callback, 0)
    return found


def _int_rect(r) -> tuple[int, int, int, int]:
    try:
        return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except (AttributeError, TypeError):
        return (0, 0, 0, 0)


def _read_text(el, attr: str) -> str:
    try:
        v = getattr(el, attr)
    except Exception:
        return ""
    return v if isinstance(v, str) else ""


def _read_value(el) -> str | None:
    """ValuePattern.Value for a text field: one call, only where `reads_value`
    said so. Outside the cache on purpose (see the module docstring)."""
    pat = _pattern(el, PATTERN_VALUE, "IUIAutomationValuePattern")
    if pat is None:
        return None
    try:
        v = pat.CurrentValue
    except Exception:
        return None
    return v if isinstance(v, str) else None


def _pattern(el, pattern_id: int, interface: str):
    iface = getattr(_worker.mod, interface, None)
    if iface is None:
        return None
    try:
        raw = el.GetCurrentPattern(pattern_id)
        if not raw:
            return None
        return raw.QueryInterface(iface)
    except Exception:
        return None


def _walk_window(hwnd: int, layer: str, out: list[uia.UiaNode], deadline: float, values: list[int]) -> None:
    """One window's subtree, cached, into `out`. Runs in the worker thread."""
    root = _worker.client.ElementFromHandle(hwnd)
    if root is None:
        return
    cached = root.BuildUpdatedCache(_worker.cache)
    stack: list[tuple[Any, int, str, bool]] = [(cached, 0, "", False)]
    while stack and len(out) < MAX_NODES and time.monotonic() < deadline:
        el, depth, ancestor, under_password = stack.pop()
        try:
            control_type = int(el.CachedControlType or 0)
        except Exception:
            continue
        password = False
        try:
            password = bool(el.CachedIsPassword)
        except Exception:
            pass
        enabled = True
        try:
            enabled = bool(el.CachedIsEnabled)
        except Exception:
            pass
        try:
            rect = _int_rect(el.CachedBoundingRectangle)
        except Exception:
            rect = (0, 0, 0, 0)
        name = uia.clean_text(_read_text(el, "CachedName"))
        value = None
        if uia.reads_value(control_type, password, under_password) and values[0] < uia.MAX_VALUES:
            values[0] += 1
            value = _read_value(el)
        out.append(
            uia.UiaNode(
                control_type=control_type,
                rect=rect,
                name=name,
                automation_id=uia.clean_text(_read_text(el, "CachedAutomationId")),
                help_text=uia.clean_text(_read_text(el, "CachedHelpText")),
                value=value,
                enabled=enabled,
                password=password,
                depth=depth,
                layer=layer,
                ancestor="" if name else ancestor,
            )
        )
        if password:
            # A password field's subtree is never read: a label under it can
            # be the secret itself in a poorly built app.
            continue
        if depth >= MAX_DEPTH:
            continue
        try:
            kids = el.GetCachedChildren()
            count = kids.Length if kids else 0
        except Exception:
            continue
        inner = name or ancestor
        for i in reversed(range(count)):
            try:
                stack.append((kids.GetElement(i), depth + 1, inner, under_password or password))
            except Exception:
                break


def read_nodes() -> list[uia.UiaNode]:
    """The window in front and the popups its process shows, one cached read.
    The caller marshals to the worker thread (`read_nodes_here` runs there)."""
    ok, nodes = _worker.submit(_read_nodes_here, timeout=READ_DEADLINE_S + 2.0)
    return nodes if ok and isinstance(nodes, list) else []


def _read_nodes_here() -> list[uia.UiaNode]:
    if user32 is None:
        return []
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return []
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    out: list[uia.UiaNode] = []
    values = [0]
    # The outer deadline covers every window: a menu that hangs must not
    # eat the window's own elements (they are read first).
    outer = time.monotonic() + READ_DEADLINE_S * MAX_WINDOWS
    for window, layer in [(hwnd, "")] + popups(pid.value, hwnd):
        deadline = min(outer, time.monotonic() + READ_DEADLINE_S)
        try:
            _walk_window(window, layer, out, deadline, values)
        except Exception:
            continue
        if len(out) >= MAX_NODES:
            break
    return out


# ---------------------------------------------------------------------- acting
def _wants(element: dict) -> tuple[str, str]:
    return (
        str(element.get("role") or ""),
        uia.clean_text(str(element.get("title") or element.get("label") or "")),
    )


def _is_wanted(el, want_role: str, want_name: str) -> bool:
    """Same role, and the same name when both have one: a control without a
    name of its own (the text inside a button) still answers."""
    try:
        control_type = int(el.CurrentControlType or 0)
    except Exception:
        return False
    if want_role and uia.role(control_type) != want_role:
        return False
    if not want_name:
        return True
    name = uia.clean_text(_read_text(el, "CurrentName"))
    return not name or name == want_name


def _hit_box(el, gx: float, gy: float) -> bool:
    try:
        r = el.CurrentBoundingRectangle
    except Exception:
        return False
    return r.left <= gx <= r.right and r.top <= gy <= r.bottom


def _match(candidate, element: dict):
    """The element the table named, from the control under the point: same
    role, and the same name when both have one. Walks up a few parents, since
    a point lands on the text inside a button or the cell inside a row."""
    want_role, want_name = _wants(element)
    cur = candidate
    for _ in range(MAX_MATCH_DEPTH):
        if cur is None:
            return None
        if _is_wanted(cur, want_role, want_name):
            return cur
        cur = _parent(cur)
    return None


def _descend(root, element: dict, gx: float, gy: float):
    """The control the point lands *inside*, when the hit was a container.

    Chrome's vertical tab strip reports the scrollable strip for a point on one
    of its tabs (`ElementFromPoint` -> AXGroup 0,0,56,1400), so walking up from
    the hit never reaches the tab; walking down a couple of levels finds it.
    Bounded, and only a control of the wanted role and name whose box holds the
    point counts: a container that merely overlaps is not the target."""
    want_role, want_name = _wants(element)
    walker = None
    try:
        walker = _worker.client.ControlViewWalker
    except Exception:
        return None
    if walker is None:
        return None
    seen = 0
    stack: list[tuple[Any, int]] = [(root, 0)]
    while stack and seen < MAX_DESCEND_NODES:
        node, depth = stack.pop()
        seen += 1
        if node is not root and _is_wanted(node, want_role, want_name) and _hit_box(node, gx, gy):
            return node
        if depth >= MAX_DESCEND_DEPTH:
            continue
        try:
            child = walker.GetFirstChildElement(node)
        except Exception:
            child = None
        while child is not None and seen + len(stack) < MAX_DESCEND_NODES:
            stack.append((child, depth + 1))
            try:
                child = walker.GetNextSiblingElement(child)
            except Exception:
                child = None
    return None


def _parent(el):
    try:
        walker = _worker.client.ControlViewWalker
        return walker.GetParentElement(el) if walker else None
    except Exception:
        return None


def _find_in_window(hwnd: int, element: dict, gx: float, gy: float):
    """The element the table named, read from the window's root the way the
    table itself is read: a control of the wanted role and name whose box holds
    the point.

    The point is not enough on its own: Chrome's vertical tab strip answers
    `ElementFromPoint` with the scrollable strip (0,0,56,1400) and that strip has
    no children at all through either tree walker, while the strip's own tree
    walk from the window root does reach the tabs. So this is the fallback for a
    press the hit test could not resolve."""
    want_role, want_name = _wants(element)
    try:
        root = _worker.client.ElementFromHandle(hwnd)
    except Exception:
        return None
    if root is None:
        return None
    try:
        root = root.BuildUpdatedCache(_worker.cache)
    except Exception:
        return None
    deadline = time.monotonic() + FIND_BUDGET_S
    seen = 0
    stack: list[tuple[Any, int]] = [(root, 0)]
    while stack and seen < MAX_FIND_NODES and time.monotonic() < deadline:
        el, depth = stack.pop()
        seen += 1
        try:
            left, top, right, bottom = _int_rect(el.CachedBoundingRectangle)
            control_type = int(el.CachedControlType or 0)
        except Exception:
            continue
        if left <= gx <= right and top <= gy <= bottom:
            if not want_role or uia.role(control_type) == want_role:
                if not want_name or uia.clean_text(_read_text(el, "CachedName")) == want_name:
                    return el
        if depth >= MAX_DEPTH:
            continue
        try:
            kids = el.GetCachedChildren()
            count = kids.Length if kids else 0
        except Exception:
            continue
        for i in reversed(range(count)):
            try:
                stack.append((kids.GetElement(i), depth + 1))
            except Exception:
                break
    return None


def _windows_in_front() -> list[int]:
    """The window in front and the popups its process shows, as the table read
    sees them."""
    if user32 is None:
        return []
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return []
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return [hwnd] + [window for window, _layer in popups(pid.value, hwnd)]


def _focus(el) -> bool:
    try:
        hr = el.SetFocus()
    except Exception:
        return False
    return hr in (0, 1)


def _press(el) -> bool:
    """Invoke, toggle, select, expand, then LegacyIAccessible's default
    action: the client's order (win/ax.rs). False: do it with the pointer."""
    pat = _pattern(el, PATTERN_INVOKE, "IUIAutomationInvokePattern")
    if pat is not None:
        try:
            pat.Invoke()
            return True
        except Exception:
            pass
    pat = _pattern(el, PATTERN_TOGGLE, "IUIAutomationTogglePattern")
    if pat is not None:
        try:
            pat.Toggle()
            return True
        except Exception:
            pass
    pat = _pattern(el, PATTERN_SELECTION_ITEM, "IUIAutomationSelectionItemPattern")
    if pat is not None:
        try:
            pat.Select()
            return True
        except Exception:
            pass
    pat = _pattern(el, PATTERN_EXPAND_COLLAPSE, "IUIAutomationExpandCollapsePattern")
    if pat is not None:
        try:
            pat.Expand()
            return True
        except Exception:
            pass
    pat = _pattern(el, PATTERN_LEGACY, "IUIAutomationLegacyIAccessiblePattern")
    if pat is not None:
        try:
            pat.DoDefaultAction()
            return True
        except Exception:
            pass
    return False


def act(element: dict, verb: str, gx: float, gy: float, timeout: float = 4.0) -> ActionResult:
    """`el_press`, `el_type` or `el_focus` on the control the table named,
    whose centre is the global point (gx, gy). A pattern failure is not an
    error: `click` asks the caller to do it with the pointer.

    A `stale_target` is retried once after a short wait: it is what a strip
    that is still scrolling or a page that is still laying out looks like, and a
    refused line stops the run (a tab switch right after a page load hit this).
    """
    ok, res = _worker.submit(lambda: _act_here(element, verb, gx, gy), timeout=timeout)
    action = res if isinstance(res, ActionResult) else ActionResult(False, "uia_failed" if not ok else str(res))
    if action.error == "stale_target":
        time.sleep(STALE_RETRY_S)
        ok, res = _worker.submit(lambda: _act_here(element, verb, gx, gy), timeout=timeout)
        action = res if isinstance(res, ActionResult) else ActionResult(False, "uia_failed" if not ok else str(res))
    return action


def _act_here(element: dict, verb: str, gx: float, gy: float) -> ActionResult:
    try:
        hit = _worker.client.ElementFromPoint(wintypes.POINT(int(gx), int(gy)))
    except Exception:
        return ActionResult(False, "uia_failed")
    target = _match(hit, element)
    if target is None:
        # A container answered for the point (a tab strip, a list, a pane): the
        # control the table named is one of its children.
        target = _descend(hit, element, gx, gy)
    if target is None:
        # A container with no children at all (Chrome's vertical tab strip):
        # look for the named control in the window tree the table came from.
        for hwnd in _windows_in_front():
            target = _find_in_window(hwnd, element, gx, gy)
            if target is not None:
                break
    if target is None:
        # The control under the point is not the one the model was shown
        # (the page scrolled, a dialog opened, the table is old).
        return ActionResult(False, "stale_target")
    try:
        if not bool(target.CurrentIsEnabled):
            return ActionResult(False, "element_disabled")
    except Exception:
        pass
    if verb == "el_focus":
        return ActionResult() if _focus(target) else ActionResult(ok=True, click=True)
    if verb == "el_press":
        if _press(target):
            return ActionResult()
        return ActionResult(ok=True, click=True)
    if verb == "el_type":
        # Focus, then the caller types into whatever has focus. A field that
        # refuses UIA focus is clicked instead: same result, real pointer.
        if _focus(target):
            return ActionResult()
        return ActionResult(ok=True, click=True)
    return ActionResult(False, f"unsupported element verb {verb}")


# ---------------------------------------------------------------------- chains
def chain(gx: float, gy: float, depth: int = 4, timeout: float = 2.0) -> list[AXElement]:
    """The element at a global point plus up to `depth` ancestors, for
    `inspect` and "this thing here" questions. Labels only: the chain is
    printed, not acted on."""
    ok, out = _worker.submit(lambda: _chain_here(gx, gy, depth), timeout=timeout)
    return out if ok and isinstance(out, list) else []


def _describe(el) -> AXElement:
    out = AXElement()
    try:
        out.role = uia.role(int(el.CurrentControlType or 0))
    except Exception:
        pass
    out.title = uia.clean_text(_read_text(el, "CurrentName"), 200)
    out.description = uia.clean_text(_read_text(el, "CurrentHelpText"), 200)
    try:
        r = _int_rect(el.CurrentBoundingRectangle)
    except Exception:
        r = (0, 0, 0, 0)
    out.x, out.y = float(r[0]), float(r[1])
    out.w, out.h = float(r[2] - r[0]), float(r[3] - r[1])
    return out


def _chain_here(gx: float, gy: float, depth: int) -> list[AXElement]:
    try:
        el = _worker.client.ElementFromPoint(wintypes.POINT(int(gx), int(gy)))
    except Exception:
        return []
    if el is None:
        return []
    out = [_describe(el)]
    for _ in range(depth):
        el = _parent(el)
        if el is None:
            break
        d = _describe(el)
        if d.role in {"AXWindow"} and len(out) > 1:
            break
        out.append(d)
    return out


# ----------------------------------------------------------------------- source
class _LocalStore(ElementStore):
    """The client's store, except that a missing first table is worth waiting
    for: on macOS nothing may ever be pushed, while here the source thread
    always reads the frame that arrived. Same bounded wait, same events."""

    async def wait_for(self, seq: int, width: int, height: int, timeout: float = 0.3):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            t = self.latest
            if t is not None and t.frame_seq >= seq:
                break
            left = end - loop.time()
            if left <= 0:
                break
            self._changed.clear()
            try:
                async with asyncio.timeout(left):  # not wait_for: tests/test_no_wait_for.py
                    await self._changed.wait()
            except TimeoutError:
                break
        return self.for_frame(width, height)


class UiaSource:
    """Keeps the brain's ElementStore fed, the way the app client's push does:
    after each new frame, read the tree and publish the table for that frame.

    A frame is only read once (its seq is remembered), and a read that finds
    nothing publishes nothing, so an old table stays until a new one arrives
    and `ElementStore.wait_for` decides whether it is recent enough.
    """

    def __init__(self, ring, loop, interval: float = 0.05):
        self.ring = ring
        self.loop = loop
        self.interval = interval
        self.store = _LocalStore()
        self.book = uia.TableBook()
        self.reads = 0
        self.nodes = 0
        self.errors = 0
        self.last_error = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "UiaSource":
        self._thread = threading.Thread(target=self._run, name="freefall-uia-source", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(1.5)

    def _run(self) -> None:
        last_seq = -1
        while not self._stop.is_set():
            frame = self.ring.newest()
            if frame is not None and frame.seq != last_seq:
                last_seq = frame.seq
                ok, payload = _worker.submit(lambda f=frame: self._read_for(f), timeout=READ_DEADLINE_S * 2 + 2.0)
                if ok and isinstance(payload, dict):
                    self._publish(payload)
                elif not ok:
                    self.errors += 1
                    self.last_error = str(payload)
            self._stop.wait(self.interval)

    def _read_for(self, frame) -> dict | None:
        nodes = _read_nodes_here()
        self.nodes = len(nodes)
        if not nodes:
            return None
        mapping = Mapping.for_frame(frame)
        return uia.to_elements(nodes, self.book.new(frame.seq), mapping, frame.seq)

    def _publish(self, payload: dict) -> None:
        try:
            table = parse_table(payload)
        except ValueError as exc:
            self.errors += 1
            self.last_error = f"invalid element table: {exc}"
            return
        self.reads += 1
        try:
            self.loop.call_soon_threadsafe(self.store.put, table)
        except RuntimeError:  # the run ended between two reads
            pass


def local_elements(ring, loop) -> UiaSource | None:
    """The CLI's element source, or None where UI Automation is unavailable
    (then the brain works from pixels, as before)."""
    if not IS_WINDOWS:
        return None
    ensure_dpi_aware()
    if not available():
        return None
    # One read now: it pays for the typelib generation and the first UIA call
    # (~0.5 s) at startup, so the first turn is not the one that waits for it.
    _worker.submit(_read_nodes_here, timeout=6.0)
    source = UiaSource(ring, loop)
    return source.start()
