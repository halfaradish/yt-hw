from __future__ import annotations

from yt_hw.adapters.free import driver as driver_module
from yt_hw.adapters.free.snapshot_script import (
    CLICK_TEXT_JS,
    PAGE_READY_JS,
    PAGE_STATE_JS,
    SNAPSHOT_JS,
)

_ALL_SCRIPTS = (SNAPSHOT_JS, CLICK_TEXT_JS, PAGE_STATE_JS, PAGE_READY_JS)


def test_js_scripts_are_playwright_function_expressions() -> None:
    for script in _ALL_SCRIPTS:
        assert script.startswith("(options) => {\n")
        assert script.rstrip().endswith("}")
        assert "document" in script
        assert len(script) > 1000


def test_snapshot_script_exposes_ready_canvas_grep_and_card_contract() -> None:
    for token in (
        "ready_state",
        "ready:",
        "loading:",
        "canvas_count",
        "canvas_detected",
        "text_hits",
        "grep_hint",
        "grep_matches",
        "clickable:",
        "ref_start",
        "max_elements",
        "data-yt-hw-free-ref",
    ):
        assert token in SNAPSHOT_JS, token
    assert "text_hits = " in SNAPSHOT_JS
    assert "grep_hint = " in SNAPSHOT_JS
    assert "item.kind = 'card'" in SNAPSHOT_JS
    assert "item.kind = 'pointer'" in SNAPSHOT_JS


def test_card_heuristic_is_generic_and_not_bound_to_known_fixtures() -> None:
    for forbidden in (
        "lesson-cardS",
        "plain-card",
        "course-card",
        "树状图",
        "雨课堂",
        "yuketang",
        "xuetangx",
    ):
        assert forbidden not in SNAPSHOT_JS, forbidden
    for allowed_token in (
        "cards?",
        "items?",
        "tiles?",
        "panels?",
        "lessons?",
        "courses?",
        "chapters?",
        "tasks?",
        "list",
        "grid",
        "row",
    ):
        assert allowed_token in SNAPSHOT_JS, allowed_token


def test_click_text_script_uses_driver_target_attribute_and_disabled_handling() -> None:
    assert driver_module._TEXT_TARGET_ATTR in CLICK_TEXT_JS
    assert "disabled" in CLICK_TEXT_JS
    assert "text_present" in CLICK_TEXT_JS
    assert "found" in CLICK_TEXT_JS


def test_page_state_and_ready_scripts_share_detection() -> None:
    assert "detectPageState()" in PAGE_STATE_JS
    assert "detectPageState().ready" in PAGE_READY_JS
    assert "loadingToken" in SNAPSHOT_JS
    assert "aria-busy" in SNAPSHOT_JS
