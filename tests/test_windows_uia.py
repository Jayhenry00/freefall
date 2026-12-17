"""The Windows element table: roles, frame arithmetic, ordering, and the
element lines on the executor. No UI Automation here (that needs a window);
`act/uia_win.py`'s reader is exercised by hand on a real desktop."""

import asyncio
import sys

import pytest

from freefall.act import uia
from freefall.act.executor import Executor
from freefall.act.mapping import Mapping
from freefall.act.quartz import DryRunBackend
from freefall.act.uia_win import ActionResult
from freefall.clock import SessionClock
from freefall.commands import Command, parse_line
from freefall.elements import MAX_ELEMENTS, parse_table
from freefall.types import DisplayGeometry, Frame
from brain_host import as_brain_host

SCREEN = Mapping(shot_w=1280, shot_h=720, origin_x=0.0, origin_y=0.0, width_pt=2560.0, height_pt=1440.0)


@pytest.fixture(autouse=True)
def _windows_brain(monkeypatch):
    as_brain_host(monkeypatch, "windows")


def frame(seq: int = 3) -> Frame:
    return Frame(
        jpeg=b"",
        width=1280,
        height=720,
        t=1.0,
        seq=seq,
        display=DisplayGeometry(1, 0.0, 0.0, 2560.0, 1440.0, 1.0),
    )


def node(control_type=uia.BUTTON, rect=(100, 200, 300, 260), **kw):
    return uia.UiaNode(control_type=control_type, rect=rect, **kw)


def test_roles_are_named_the_way_the_brain_reads_them():
    assert uia.role(uia.EDIT) == "AXTextField"
    assert uia.role(uia.BUTTON) == "AXButton"
    assert uia.role(uia.SPLIT_BUTTON) == "AXButton"
    assert uia.role(uia.DATA_ITEM) == "AXCell"
    assert uia.role(uia.LIST_ITEM) == "AXRow"
    assert uia.role(uia.COMBO_BOX) == "AXComboBox"
    # A page is not a field: the gate's focus floor must keep asking.
    assert uia.role(uia.DOCUMENT) == "AXWebArea"
    assert uia.role(99999) == "AXGroup"


def test_text_field_roles_reach_the_focus_floor():
    from freefall.brain.loop import TEXT_ROLES

    assert uia.role(uia.EDIT) in TEXT_ROLES
    assert uia.role(uia.DOCUMENT) not in TEXT_ROLES
    # The fast path and the gate's name floor read AXInputRoles.
    from freefall.safety.gate import FAST_INPUT_ROLES

    assert uia.role(uia.EDIT) in FAST_INPUT_ROLES or uia.role(uia.EDIT) == "AXTextField"


def test_values_are_read_for_fields_only():
    assert uia.reads_value(uia.EDIT, False, False)
    assert uia.reads_value(uia.COMBO_BOX, False, False)
    assert not uia.reads_value(uia.EDIT, True, False)  # a password field
    assert not uia.reads_value(uia.EDIT, False, True)  # under one
    assert not uia.reads_value(uia.TEXT, False, False)
    assert len(uia.clip_value("x" * 500)) == uia.MAX_VALUE_CHARS == 200


def test_screen_points_map_into_the_frame():
    # The frame is half the screen's size here, so every box halves.
    payload = uia.to_elements([node(rect=(100, 200, 300, 260))], "t1", SCREEN, 7)
    assert payload["frame"] == [1280, 720]
    assert payload["frame_seq"] == 7
    el = payload["elements"][0]
    assert (el["n"], el["role"]) == (1, "AXButton")
    assert (el["x"], el["y"], el["w"], el["h"]) == (50, 100, 100, 30)


def test_a_second_display_offsets_its_elements():
    right = Mapping(shot_w=960, shot_h=540, origin_x=2560.0, origin_y=0.0, width_pt=1920.0, height_pt=1080.0)
    payload = uia.to_elements([node(rect=(2560, 0, 4480, 1080))], "t1", right, 1)
    assert [(e["x"], e["y"], e["w"], e["h"]) for e in payload["elements"]] == [(0, 0, 960, 540)]
    # An element of the left display is not on this frame at all.
    assert uia.to_elements([node(rect=(0, 0, 200, 200))], "t1", right, 1)["elements"] == []


def test_elements_off_the_frame_or_without_size_are_dropped():
    assert uia.to_elements([node(rect=(5000, 3000, 5100, 3100))], "t1", SCREEN, 1)["elements"] == []
    assert uia.to_elements([node(rect=(10, 10, 10, 10))], "t1", SCREEN, 1)["elements"] == []


def test_names_are_cleaned_and_capped():
    payload = uia.to_elements([node(name="Se\u200bnd\n  now ", help_text=" tooltip ")], "t1", SCREEN, 1)
    el = payload["elements"][0]
    assert el["title"] == "Send now"
    assert el["label"] == "tooltip"
    assert uia.clean_text("x" * 400) == "x" * 200


def test_actionable_and_open_menus_come_first():
    nodes = [
        node(uia.TEXT, (10, 10, 120, 40), name="caption"),
        node(uia.BUTTON, (100, 100, 200, 150), name="Ok"),
        node(uia.MENU_ITEM, (300, 300, 400, 330), name="Open", layer="menu"),
        node(uia.PANE, (500, 500, 600, 600)),
    ]
    roles = [e["role"] for e in uia.to_elements(nodes, "t1", SCREEN, 1)["elements"]]
    assert roles == ["AXMenuItem", "AXButton", "AXStaticText", "AXGroup"]
    assert uia.to_elements(nodes, "t1", SCREEN, 1)["elements"][0]["layer"] == "menu"


def test_an_unnamed_element_carries_its_ancestor():
    nodes = [node(uia.BUTTON, (100, 100, 200, 160), ancestor="Message actions")]
    el = uia.to_elements(nodes, "t1", SCREEN, 1)["elements"][0]
    assert "title" not in el
    assert el["ancestor"] == "Message actions"


def test_a_disabled_element_is_listed_as_disabled():
    el = uia.to_elements([node(uia.BUTTON, (100, 100, 200, 160), name="Save", enabled=False)], "t1", SCREEN, 1)
    assert el["elements"][0]["enabled"] is False


def test_duplicate_elements_are_one_element():
    nodes = [
        node(uia.BUTTON, (100, 100, 200, 160), name="Save"),
        node(uia.BUTTON, (100, 100, 200, 160), name="Save"),
        node(uia.BUTTON, (100, 100, 200, 160), name="Save"),
    ]
    els = uia.to_elements(nodes, "t1", SCREEN, 1)["elements"]
    assert len(els) == 1
    assert [e["n"] for e in els] == [1]


def test_the_table_stops_at_the_brain_limit():
    nodes = [node(uia.BUTTON, (10 + i, 10, 40 + i, 40), name=f"b{i}") for i in range(MAX_ELEMENTS + 20)]
    payload = uia.to_elements(nodes, "t1", SCREEN, 1)
    assert len(payload["elements"]) == MAX_ELEMENTS
    assert payload["truncated"] is True
    table = parse_table(payload)
    assert len(table) == MAX_ELEMENTS and table.truncated


def test_payload_parses_into_the_brain_table():
    payload = uia.to_elements(
        [node(uia.EDIT, (200, 200, 600, 260), name="Name", value="Jev"), node(uia.BUTTON, (700, 200, 760, 260))],
        "w3-1",
        SCREEN,
        3,
    )
    table = parse_table(payload)
    assert table.table == "w3-1" and table.frame_seq == 3
    assert table.fits(1280, 720)
    assert "textfield \"Name\" = \"Jev\"" in table.lines()[0]


def test_table_ids_never_repeat():
    book = uia.TableBook()
    ids = [book.new(seq) for seq in (1, 1, 2)]
    assert len(set(ids)) == 3


# ---------------------------------------------------------------- executor
FIELD = {"role": "AXTextField", "x": 300, "y": 200, "w": 200, "h": 40, "title": "Name", "table": "w3-1"}


def element_cmd(verb: str, text: str | None = None) -> Command:
    args = {"el": 1, "element": FIELD, "table": "w3-1"}
    if text is not None:
        args["text"] = text
    line = f"{verb} #1" if text is None else f"type #1 {text!r}"
    return Command(verb, args, line, 0)


class Actor:
    def __init__(self, result=None, raises=None):
        self.result = result if result is not None else ActionResult()
        self.raises = raises
        self.calls = []

    def __call__(self, el, verb, gx, gy):
        self.calls.append((verb, gx, gy))
        if self.raises is not None:
            raise self.raises
        return self.result


def run(executor, cmd):
    return asyncio.run(executor.execute(cmd, frame()))


def test_without_an_actor_element_lines_are_refused():
    res = run(Executor(DryRunBackend(), SessionClock()), element_cmd("el_press"))
    assert "element table" in res.error


def test_a_pattern_press_posts_nothing_and_announces_where():
    backend = DryRunBackend()
    actor = Actor()
    executor = Executor(backend, SessionClock(), live=True, element_actor=actor)
    seen = []
    executor.announce = seen.append
    res = run(executor, element_cmd("el_press"))
    assert res.error is None and res.injected
    assert backend.posted == []
    # The centre of the element, in global points (the frame is half size).
    assert actor.calls == [("el_press", 801.0, 441.0)]
    assert [(e.kind, e.x, e.y) for e in seen] == [("mouse_move", 801.0, 441.0)]


def test_a_refused_pattern_falls_back_to_a_real_click():
    backend = DryRunBackend()
    executor = Executor(backend, SessionClock(), live=True, element_actor=Actor(ActionResult(ok=True, click=True)))
    res = run(executor, element_cmd("el_press"))
    assert res.error is None
    assert [e.kind for e in backend.posted] == ["mouse_move", "mouse_down", "mouse_up"]
    assert backend.posted[0].x == 801.0


def test_typing_by_element_types_after_focusing():
    backend = DryRunBackend()
    executor = Executor(backend, SessionClock(), live=True, element_actor=Actor())
    res = run(executor, element_cmd("el_type", "Jev"))
    assert res.error is None
    assert [e.kind for e in backend.posted] == ["unicode"]
    assert backend.posted[0].text == "Jev"


def test_typing_by_element_clicks_first_when_focus_fails():
    backend = DryRunBackend()
    executor = Executor(backend, SessionClock(), live=True, element_actor=Actor(ActionResult(ok=True, click=True)))
    res = run(executor, element_cmd("el_type", "Jev"))
    assert [e.kind for e in backend.posted] == ["mouse_move", "mouse_down", "mouse_up", "unicode"]


def test_a_client_refusal_stops_the_line():
    executor = Executor(
        DryRunBackend(), SessionClock(), live=True, element_actor=Actor(ActionResult(False, "stale_target"))
    )
    res = run(executor, element_cmd("el_press"))
    assert res.error == "stale_target" and not res.injected


def test_a_broken_actor_does_not_stop_the_run():
    executor = Executor(DryRunBackend(), SessionClock(), live=True, element_actor=Actor(raises=OSError("gone")))
    res = run(executor, element_cmd("el_press"))
    assert "element action failed" in res.error


def test_dry_run_plans_the_pointer_work_and_calls_no_actor():
    backend = DryRunBackend()
    actor = Actor()
    executor = Executor(backend, SessionClock(), live=False, element_actor=actor)
    res = run(executor, element_cmd("el_type", "Jev"))
    assert res.error is None and not res.injected
    assert actor.calls == []
    assert [e.kind for e in res.events] == ["mouse_move", "mouse_down", "mouse_up", "unicode"]


def test_an_element_line_needs_the_frame():
    executor = Executor(DryRunBackend(), SessionClock(), live=True, element_actor=Actor())
    res = asyncio.run(executor.execute(element_cmd("el_press"), None))
    assert "without a screen frame" in res.error


def test_parse_line_builds_the_element_command_from_the_table():
    table = parse_table(uia.to_elements([node(uia.EDIT, (200, 200, 600, 260), name="Name")], "w3-1", SCREEN, 3))
    cmd = parse_line('type #1 "Jev"', width=1280, height=720, elements=table)
    assert cmd.verb == "el_type"
    assert cmd.args["text"] == "Jev"
    assert cmd.args["table"] == "w3-1"
    assert cmd.args["element"]["role"] == "AXTextField"


@pytest.mark.skipif(sys.platform != "win32", reason="UI Automation is Windows only")
def test_the_reader_answers_on_windows():
    from freefall.act import uia_win

    assert uia_win.available()


# ------------------------------------------------- a press the hit test cannot place
class FakeRect:
    def __init__(self, left: int, top: int, right: int, bottom: int):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class FakeEl:
    """Enough of an IUIAutomationElement for the walk: a type, a box, a name,
    and the children/sibling links the tree walkers hand out."""

    def __init__(self, control_type: int, rect: tuple[int, int, int, int], name: str = "", children=()):
        self.CurrentControlType = control_type
        self.CurrentBoundingRectangle = FakeRect(*rect)
        self.CurrentName = name
        self.children = list(children)
        self.siblings: list = [self]
        self.index = 0
        for i, child in enumerate(self.children):
            child.siblings = self.children
            child.index = i


class FakeWalker:
    def GetFirstChildElement(self, el):
        return el.children[0] if el.children else None

    def GetNextSiblingElement(self, el):
        nxt = el.index + 1
        return el.siblings[nxt] if nxt < len(el.siblings) else None


class FakeClient:
    def __init__(self):
        self.ControlViewWalker = FakeWalker()


@pytest.fixture()
def fake_client(monkeypatch):
    from freefall.act import uia_win

    monkeypatch.setattr(uia_win._worker, "client", FakeClient(), raising=False)
    return uia_win


def _tab_or_none(walker_mod, strip, element, gx, gy):
    return walker_mod._descend(strip, element, gx, gy)


def test_a_press_inside_a_container_finds_the_control_it_names(fake_client):
    """Chrome's vertical tab strip answers ElementFromPoint with the strip
    itself, and that strip has no children through either tree walker; the table
    is still read from the window root. The press has to reach the tab."""
    strip = FakeEl(uia.GROUP, (0, 0, 56, 1400))
    tab = FakeEl(uia.TAB_ITEM, (12, 155, 44, 185), name="QQ开放平台")
    below = FakeEl(uia.TAB_ITEM, (12, 187, 44, 217), name="QQ机器人")
    strip.children = [tab, below]
    for i, child in enumerate(strip.children):
        child.siblings, child.index = strip.children, i

    element = {"role": "AXTab", "title": "QQ开放平台"}
    assert _tab_or_none(fake_client, strip, element, 28.0, 170.0) is tab
    # The same name is not a match somewhere else: the point decides.
    assert _tab_or_none(fake_client, strip, element, 28.0, 200.0) is None


def test_a_container_that_merely_overlaps_is_not_the_target(fake_client):
    strip = FakeEl(uia.GROUP, (0, 0, 56, 1400))
    tab = FakeEl(uia.TAB_ITEM, (0, 0, 12, 12), name="QQ开放平台")  # box far from the point
    strip.children = [tab]
    tab.siblings, tab.index = strip.children, 0
    assert fake_client._descend(strip, {"role": "AXTab", "title": "QQ开放平台"}, 28.0, 170.0) is None


def test_a_control_without_a_name_of_its_own_still_answers(fake_client):
    # The text inside a button has no name; the table named the button.
    inner = FakeEl(uia.BUTTON, (100, 100, 200, 140), name="")
    assert fake_client._is_wanted(inner, "AXButton", "Send")


def test_a_stale_press_is_tried_once_more(fake_client, monkeypatch):
    """A tab switch right after a page load landed on a strip that was still
    scrolling, and a refused line stops the run: one retry is worth it."""
    answers = [ActionResult(False, "stale_target"), ActionResult()]

    def submit(fn, timeout=None):
        return True, answers.pop(0)

    monkeypatch.setattr(fake_client._worker, "submit", submit)
    monkeypatch.setattr(fake_client.time, "sleep", lambda _s: None)
    res = fake_client.act({"role": "AXTab", "title": "QQ机器人"}, "el_press", 28.0, 202.0)
    assert res.ok and answers == []


def test_a_stale_press_that_stays_stale_is_refused(fake_client, monkeypatch):
    calls = []

    def submit(fn, timeout=None):
        calls.append(1)
        return True, ActionResult(False, "stale_target")

    monkeypatch.setattr(fake_client._worker, "submit", submit)
    monkeypatch.setattr(fake_client.time, "sleep", lambda _s: None)
    res = fake_client.act({"role": "AXTab", "title": "QQ机器人"}, "el_press", 28.0, 202.0)
    assert not res.ok and res.error == "stale_target"
    assert len(calls) == 2  # one retry, not a loop

