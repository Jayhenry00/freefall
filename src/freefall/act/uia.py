"""Windows UI Automation reads -> the element table the brain plans on.

On macOS the app client reads AX and pushes `ax.elements`; on Windows the CLI
is its own client, so `act.win_uia` reads the UI Automation tree of the window
in front and this module turns it into the same table. `press #N`,
`type #N "..."` and `focus #N` then work locally, and the safety gate can name
what Space or Return is about to press instead of asking every time.

Only this module is pure: the COM reader hands it plain nodes, so the role
mapping, the privacy rules, the ordering and the frame arithmetic are testable
on any OS (the Rust client's `uia.rs` is tested the same way).

Roles are AX names (`AXTextField`), not the client's short ones: the rest of
the brain already speaks AX (`elements.ACTIONABLE`, `SafetyGate.fast_field`,
`loop.TEXT_ROLES`), and `commands.element_role` strips the prefix for prompts.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ..elements import LAYERS, MAX_ELEMENTS, MAX_WIRE_ELEMENTS, TEXT_KEYS
from .mapping import Mapping

# UIA_*ControlTypeId values (uiautomationclient.h).
BUTTON = 50000
CALENDAR = 50001
CHECK_BOX = 50002
COMBO_BOX = 50003
EDIT = 50004
HYPERLINK = 50005
IMAGE = 50006
LIST_ITEM = 50007
LIST = 50008
MENU = 50009
MENU_BAR = 50010
MENU_ITEM = 50011
PROGRESS_BAR = 50012
RADIO_BUTTON = 50013
SCROLL_BAR = 50014
SLIDER = 50015
SPINNER = 50016
STATUS_BAR = 50017
TAB = 50018
TAB_ITEM = 50019
TEXT = 50020
TOOL_BAR = 50021
TOOL_TIP = 50022
TREE = 50023
TREE_ITEM = 50024
CUSTOM = 50025
GROUP = 50026
THUMB = 50027
DATA_GRID = 50028
DATA_ITEM = 50029
DOCUMENT = 50030
SPLIT_BUTTON = 50031
WINDOW = 50032
PANE = 50033
HEADER = 50034
HEADER_ITEM = 50035
TABLE = 50036
TITLE_BAR = 50037
SEPARATOR = 50038

CONTROL_ROLES: dict[int, str] = {
    BUTTON: "AXButton",
    SPLIT_BUTTON: "AXButton",
    CHECK_BOX: "AXCheckBox",
    COMBO_BOX: "AXComboBox",
    EDIT: "AXTextField",
    HYPERLINK: "AXLink",
    IMAGE: "AXImage",
    LIST_ITEM: "AXRow",
    MENU_ITEM: "AXMenuItem",
    RADIO_BUTTON: "AXRadioButton",
    SLIDER: "AXSlider",
    SPINNER: "AXIncrementor",
    TAB_ITEM: "AXTab",
    TEXT: "AXStaticText",
    TREE_ITEM: "AXRow",
    DATA_ITEM: "AXCell",
    # A whole page or document is not a text field: the gate's focus floor
    # would read it as "typing lands in a field" and stop asking.
    DOCUMENT: "AXWebArea",
    WINDOW: "AXWindow",
    GROUP: "AXGroup",
    PANE: "AXGroup",
    MENU: "AXMenu",
    MENU_BAR: "AXMenuBar",
    LIST: "AXList",
    TREE: "AXOutline",
    TABLE: "AXTable",
    DATA_GRID: "AXTable",
    TOOL_BAR: "AXToolbar",
    STATUS_BAR: "AXGroup",
    TAB: "AXTabGroup",
    TOOL_TIP: "AXHelpTag",
    TITLE_BAR: "AXGroup",
    HEADER: "AXGroup",
    HEADER_ITEM: "AXCell",
    SCROLL_BAR: "AXScrollBar",
    PROGRESS_BAR: "AXProgressIndicator",
    SEPARATOR: "AXSplitter",
    CALENDAR: "AXGrid",
    THUMB: "AXValueIndicator",
}

# Roles the planner can act on by id (the client lists them first).
ACTIONABLE_ROLES = {
    "AXButton",
    "AXCheckBox",
    "AXRadioButton",
    "AXMenuItem",
    "AXLink",
    "AXTab",
    "AXTextField",
    "AXTextArea",
    "AXSearchField",
    "AXComboBox",
    "AXCell",
    "AXRow",
    "AXSlider",
    "AXIncrementor",
}

# Longest field value put in a table (uia.rs MAX_VALUE_CHARS).
MAX_VALUE_CHARS = 200
# Values cost one cross-process call each: a page of fields must not stall a
# turn. Names and ids come with the cached read and are not counted.
MAX_VALUES = 24


def role(control_type: int) -> str:
    return CONTROL_ROLES.get(control_type, "AXGroup")


def reads_value(control_type: int, password: bool, under_password: bool) -> bool:
    """Text fields and combo boxes only, never a password field, never
    anything under one."""
    return not password and not under_password and control_type in (EDIT, COMBO_BOX)


def clip_value(v: str) -> str:
    return v[:MAX_VALUE_CHARS]


def _printable_chars(text: str) -> Iterator[str]:
    for ch in text:
        if ch.isprintable():
            yield ch
        elif unicodedata.category(ch) != "Cf":
            yield " "


def clean_text(v: Any, limit: int = 200) -> str:
    """One line of printable text, spaces collapsed, capped. Format
    characters (zero-width, soft hyphen, direction marks) are dropped rather
    than spaced, so a name reads as the gate expects it."""
    if not isinstance(v, str) or not v:
        return ""
    if not v.isprintable():
        v = "".join(_printable_chars(v))
    return " ".join(v.split())[:limit]


@dataclass
class UiaNode:
    """One element as the COM reader saw it: screen pixels, no frame space."""

    control_type: int
    rect: tuple[int, int, int, int]  # left, top, right, bottom (screen px)
    name: str = ""
    automation_id: str = ""
    help_text: str = ""
    value: str | None = None
    enabled: bool = True
    password: bool = False
    depth: int = 0
    # The open menu, dialog or popup this node sits in ("" for the window).
    layer: str = ""
    # The nearest named ancestor of an element without a name of its own.
    ancestor: str = ""

    @property
    def area(self) -> int:
        left, top, right, bottom = self.rect
        return max(0, right - left) * max(0, bottom - top)


def _frame_rect(rect: tuple[int, int, int, int], m: Mapping) -> tuple[int, int, int, int]:
    """Screen pixels -> the frame's pixels (the screenshot the model sees)."""
    left, top, right, bottom = rect
    sx, sy = m.shot_w / m.width_pt, m.shot_h / m.height_pt
    x0 = round((left - m.origin_x) * sx)
    x1 = round((right - m.origin_x) * sx)
    y0 = round((top - m.origin_y) * sy)
    y1 = round((bottom - m.origin_y) * sy)
    return x0, y0, x1 - x0, y1 - y0


def _visible(node: UiaNode, m: Mapping) -> tuple[int, int, int, int] | None:
    """The element in frame pixels, or None when the model cannot see it: no
    size, or its centre outside the frame (nothing the screenshot does not
    show reaches a model through the table)."""
    if node.area <= 0:
        return None
    x, y, w, h = _frame_rect(node.rect, m)
    if w <= 0 or h <= 0:
        return None
    cx, cy = x + w // 2, y + h // 2
    if not (0 <= cx < m.shot_w and 0 <= cy < m.shot_h):
        return None
    return x, y, w, h


def _rank(node: UiaNode) -> int:
    """client order: the open menu or dialog first, then what can be acted on
    and is enabled, then anything with a name, then the rest."""
    if node.layer in LAYERS:
        return 0
    if node.enabled and role(node.control_type) in ACTIONABLE_ROLES:
        return 1
    if node.name or node.automation_id or node.help_text:
        return 2
    return 3


def ordered(nodes: list[UiaNode]) -> list[UiaNode]:
    """Stable: within a rank the tree order the reader walked."""
    return sorted(nodes, key=lambda n: (_rank(n), n.depth))


def to_elements(nodes: list[UiaNode], table_id: str, mapping: Mapping, frame_seq: int) -> dict:
    """The `ax.elements` payload for `elements.parse_table` (and the stub).
    Elements are numbered 1.. in client order, in the frame's pixels."""
    out: list[dict] = []
    seen: set[tuple] = set()
    dropped = 0
    for node in ordered(nodes):
        box = _visible(node, mapping)
        if box is None:
            continue
        x, y, w, h = box
        name = clean_text(node.name)
        item: dict[str, Any] = {
            "n": len(out) + 1,
            "role": role(node.control_type),
            "x": x,
            "y": y,
            "w": w,
            "h": h,
        }
        texts = {
            "title": name,
            "label": clean_text(node.help_text),
            "id": clean_text(node.automation_id),
            "value": clip_value(clean_text(node.value, MAX_VALUE_CHARS)) if node.value else "",
            "ancestor": clean_text(node.ancestor) if not name else "",
        }
        for key in TEXT_KEYS:
            if key in texts and texts[key]:
                item[key] = texts[key]
        if not node.enabled:
            item["enabled"] = False
        if node.layer in LAYERS:
            item["layer"] = node.layer
        # Two elements with the same role in the same box and nothing to tell
        # them apart are one element as far as the model is concerned.
        key = (item["role"], x, y, w, h, item.get("title", ""), item.get("value", ""))
        if key in seen:
            continue
        seen.add(key)
        if len(out) >= MAX_ELEMENTS:
            dropped += 1
            continue
        out.append(item)
    payload: dict[str, Any] = {
        "table": table_id,
        "frame_seq": frame_seq,
        "frame": [mapping.shot_w, mapping.shot_h],
        "elements": out[:MAX_WIRE_ELEMENTS],
    }
    if dropped:
        payload["truncated"] = True
    return payload


@dataclass
class TableBook:
    """Names each read, so a table is never mistaken for another: the id
    carries the frame it was read for and a counter, and the executor can tell
    a line written for an older read from one for the table now on screen."""

    table: str = ""
    reads: int = 0

    def new(self, seq: int) -> str:
        self.reads += 1
        self.table = f"w{max(0, seq)}-{self.reads}"
        return self.table
