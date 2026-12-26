from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, sync_playwright

from yt_hw.adapters.free.driver import FreeBrowserDriver
from yt_hw.domain.errors import FreeModeError

_FIXTURE = """<!doctype html>
<html>
<head><title>Fixture home</title></head>
<body>
  <h1>Fixture home</h1>
  <p id="intro">Some visible text for waiting.</p>
  <label for="name">姓名</label>
  <input id="name" name="name" placeholder="placeholder-name">
  <input id="secret" type="password" aria-label="密码" value="pw">
  <input id="agree" type="checkbox" aria-label="同意">
  <button id="go" aria-label="提交答案" onclick="submitPage()">默认文本</button>
  <button id="disabled" disabled>不可用</button>
  <div id="out">未点击</div>
  <textarea id="note" aria-label="备注"></textarea>
  <select id="choice" aria-label="选择">
    <option value="a">A</option><option value="b">B</option>
  </select>
  <div style="height: 2000px">占位</div>
  <button id="bottom">底部按钮</button>
  <script>
    function submitPage() {
      document.getElementById('out').innerText = 'clicked';
      document.title = 'Done';
    }
    document.getElementById('name').addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        document.getElementById('out').innerText = 'enter:' + event.target.value;
      }
    });
  </script>
</body>
</html>
"""


@pytest.fixture(scope="module")
def browser_page(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Page, Path]]:
    playwright = sync_playwright().start()
    browser: Browser | None = None
    try:
        try:
            browser = playwright.chromium.launch(headless=True, channel="chrome")
        except Exception as exc:  # no local Chrome: keep the suite offline-safe
            pytest.skip(f"需要本机 Chrome 才能运行自由模式浏览器夹具测试：{exc}")
        context = browser.new_context(viewport={"width": 1000, "height": 700})
        page = context.new_page()
        session_dir = tmp_path_factory.mktemp("free-driver-session")
        yield page, session_dir
    finally:
        if browser is not None:
            browser.close()
        playwright.stop()


def _driver(page: Page, session_dir: Path) -> FreeBrowserDriver:
    return FreeBrowserDriver(page.context, session_dir)


def _element(snapshot: dict[str, Any], *, role: str, name: str) -> dict[str, Any]:
    elements = snapshot["elements"]
    assert isinstance(elements, list)
    for element in elements:
        if (
            isinstance(element, dict)
            and element.get("role") == role
            and element.get("name") == name
        ):
            return element
    raise AssertionError(f"snapshot 缺少 {role}:{name}：{elements!r}")


def test_snapshot_lists_interactive_elements_and_text(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    page.unroute("**/*")
    page.set_content(_FIXTURE)
    snapshot = _driver(page, session_dir).snapshot()

    assert snapshot["url"] == page.url
    assert snapshot["title"] == "Fixture home"
    assert "Fixture home" in snapshot["text"]
    assert snapshot["text_truncated"] is False
    assert snapshot["elements_truncated"] is False

    submit = _element(snapshot, role="button", name="提交答案")
    assert submit["ref"].startswith("e")
    disabled = _element(snapshot, role="button", name="不可用")
    assert disabled.get("disabled") is True

    name_input = _element(snapshot, role="textbox", name="姓名")
    assert name_input.get("value") == ""
    password = _element(snapshot, role="textbox", name="密码")
    assert "value" not in password  # password fields never echo their value

    checkbox = _element(snapshot, role="checkbox", name="同意")
    assert checkbox.get("checked") is False
    select = _element(snapshot, role="combobox", name="选择")
    assert select.get("value") == "a"
    _element(snapshot, role="button", name="底部按钮")
    _element(snapshot, role="textbox", name="备注")


def test_fill_click_press_and_wait_round_trip(browser_page: tuple[Page, Path]) -> None:
    page, session_dir = browser_page
    page.set_content(_FIXTURE)
    driver = _driver(page, session_dir)

    name_input = _element(driver.snapshot(), role="textbox", name="姓名")
    name_ref = str(name_input["ref"])
    driver.fill(name_ref, "小明")
    assert _element(driver.snapshot(), role="textbox", name="姓名")["value"] == "小明"

    driver.type_text(name_ref, "!")
    after_type = _element(driver.snapshot(), role="textbox", name="姓名")
    assert "!" in str(after_type["value"])

    submit = _element(driver.snapshot(), role="button", name="提交答案")
    clicked = driver.click(ref=str(submit["ref"]))
    assert clicked["clicked"] is True
    assert page.title() == "Done"
    wait_result = driver.wait(text="clicked", timeout_ms=2000)
    assert wait_result["condition"] == "text"
    assert driver.evaluate("document.getElementById('out').innerText") == {"result": "clicked"}

    page.set_content(_FIXTURE)
    driver.fill(str(_element(driver.snapshot(), role="textbox", name="姓名")["ref"]), "小明")
    name_ref = str(_element(driver.snapshot(), role="textbox", name="姓名")["ref"])
    driver.press("Enter", ref=name_ref)
    assert "enter:小明" in driver.snapshot()["text"]
    assert driver.wait(selector="#out", timeout_ms=2000)["condition"] == "selector"


def test_click_by_coordinates_and_checkbox_state(browser_page: tuple[Page, Path]) -> None:
    page, session_dir = browser_page
    page.set_content(_FIXTURE)
    driver = _driver(page, session_dir)
    checkbox = _element(driver.snapshot(), role="checkbox", name="同意")
    driver.click(ref=str(checkbox["ref"]))
    assert _element(driver.snapshot(), role="checkbox", name="同意").get("checked") is True
    box = page.locator("#agree").bounding_box()
    assert box is not None
    driver.click(x=int(box["x"] + box["width"] / 2), y=int(box["y"] + box["height"] / 2))
    assert _element(driver.snapshot(), role="checkbox", name="同意").get("checked") is False


def test_screenshot_is_saved_by_digest_and_supports_full_page(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    page.set_content(_FIXTURE)
    driver = _driver(page, session_dir)

    shot = driver.shot()
    path = Path(str(shot["path"]))
    data = path.read_bytes()
    assert path.parent == session_dir / "screenshots"
    assert path.name == f"{hashlib.sha256(data).hexdigest()}.png"
    assert shot["sha256"] == hashlib.sha256(data).hexdigest()
    assert shot["bytes"] == len(data)
    assert shot["full_page"] is False
    assert data.startswith(b"\x89PNG")

    full = driver.shot(full_page=True)
    full_path = Path(str(full["path"]))
    assert full["full_page"] is True
    assert full_path.exists()
    assert full["sha256"] == hashlib.sha256(full_path.read_bytes()).hexdigest()


def test_scroll_moves_page_and_eval_returns_json(browser_page: tuple[Page, Path]) -> None:
    page, session_dir = browser_page
    page.set_content(_FIXTURE)
    driver = _driver(page, session_dir)
    assert driver.evaluate("window.scrollY") == {"result": 0}

    driver.scroll(direction="down", amount=300)
    page.wait_for_timeout(100)
    scrolled = driver.evaluate("window.scrollY")
    assert isinstance(scrolled["result"], (int, float))
    assert scrolled["result"] > 0
    driver.evaluate("window.scrollTo(0, 0)")
    assert driver.evaluate("({answer: 42, list: [1, 2, 3]})") == {
        "result": {"answer": 42, "list": [1, 2, 3]}
    }


def test_goto_uses_playwright_routing_and_rejects_non_http_urls(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    driver = _driver(page, session_dir)

    def route_handler(route: Any) -> None:
        route.fulfill(
            status=200,
            content_type="text/html; charset=utf-8",
            body="<html><head><title>Routed lesson</title></head>"
            "<body><h1>Routed lesson</h1><button>开始</button></body></html>",
        )

    page.route("https://example.invalid/**", route_handler)
    result = driver.goto("https://example.invalid/lesson?from=fixture")
    assert result["navigated"] is True
    assert result["url"] == "https://example.invalid/lesson?from=fixture"
    assert result["title"] == "Routed lesson"
    assert driver.wait(url="example.invalid/lesson", timeout_ms=1000)["condition"] == "url"
    snapshot = driver.snapshot()
    assert "Routed lesson" in snapshot["text"]
    _element(snapshot, role="button", name="开始")
    with pytest.raises(FreeModeError, match="等待 URL"):
        driver.wait(url="never-present", timeout_ms=200)

    for bad_url in ("file:///C:/Windows/win.ini", "javascript:alert(1)", "not-a-url"):
        with pytest.raises(FreeModeError, match="goto"):
            driver.goto(bad_url)


def test_invalid_arguments_raise_clear_errors_without_waiting(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    page.set_content(_FIXTURE)
    driver = _driver(page, session_dir)

    with pytest.raises(FreeModeError, match="无效的元素引用"):
        driver.click(ref="not-a-ref")
    with pytest.raises(FreeModeError, match="二选一"):
        driver.click(ref="e1", x=1, y=2)
    with pytest.raises(FreeModeError, match="同时给出"):
        driver.click()
    with pytest.raises(FreeModeError, match="button"):
        driver.click(ref="e1", button="back")
    with pytest.raises(FreeModeError, match="只能给出"):
        driver.wait()
    with pytest.raises(FreeModeError, match="只能给出"):
        driver.wait(text="x", ms=1)
    with pytest.raises(FreeModeError, match="script"):
        driver.evaluate("  ")
    with pytest.raises(FreeModeError, match="direction"):
        driver.scroll(direction="sideways", amount=10)
