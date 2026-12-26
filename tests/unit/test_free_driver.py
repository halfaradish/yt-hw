from __future__ import annotations

import hashlib
import time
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
            browser = playwright.chromium.launch(headless=True)
        except Exception as bundled_exc:
            try:
                browser = playwright.chromium.launch(headless=True, channel="chrome")
            except Exception as exc:  # no Chromium/Chrome: keep the suite offline-safe
                pytest.skip(
                    "需要本机 Chromium 或 Chrome 才能运行自由模式浏览器夹具测试："
                    f"{bundled_exc}; {exc}"
                )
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
    after_fill = driver.snapshot()
    assert _element(after_fill, role="textbox", name="姓名")["value"] == "小明"

    fresh_name = _element(after_fill, role="textbox", name="姓名")
    driver.type_text(str(fresh_name["ref"]), "!")
    after_type = _element(driver.snapshot(), role="textbox", name="姓名")
    assert "!" in str(after_type["value"])

    submit = _element(driver.snapshot(), role="button", name="提交答案")
    clicked = driver.click(ref=str(submit["ref"]))
    assert clicked["clicked"] is True
    assert page.title() == "Done"
    wait_result = driver.wait(text="clicked", timeout_ms=2000)
    assert wait_result["condition"] == "text"
    assert driver.evaluate("document.getElementById('out').innerText")["result"] == "clicked"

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
    assert driver.evaluate("window.scrollY")["result"] == 0

    driver.scroll(direction="down", amount=300)
    page.wait_for_timeout(100)
    scrolled = driver.evaluate("window.scrollY")
    assert isinstance(scrolled["result"], (int, float))
    assert scrolled["result"] > 0
    driver.evaluate("window.scrollTo(0, 0)")
    assert driver.evaluate("({answer: 42, list: [1, 2, 3]})")["result"] == {
        "answer": 42,
        "list": [1, 2, 3],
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


_COURSE_FIXTURE = """<!doctype html>
<html>
<head>
  <title>Course home</title>
  <style>
    .course-card, .tab { cursor: pointer; }
    .course-card { position: relative; min-height: 72px; padding-right: 48px; }
    .course-card .icon-btn, .course-card .course-menu { position: absolute; right: 4px; top: 4px; }
  </style>
</head>
<body>
  <div class="tabs">
    <div role="tab" aria-selected="true" class="tab" data-tab="学习日志">学习日志</div>
    <div class="tab" data-tab="公告">公告</div>
    <div class="tab" data-tab="成绩单">成绩单</div>
  </div>
  <div id="tab-out">学习日志</div>
  <div class="course-list">
    <div class="course-card" data-course="汇编程序设计">
      <span>汇编程序设计</span><span>华蓓</span>
    </div>
    <div class="course-card" data-course="数据结构">
      <span>数据结构</span>
      <button class="icon-btn" aria-label=""><svg width="12" height="12"></svg></button>
    </div>
    <div class="plain-card" data-course="概率论">
      <span>概率论</span>
      <button class="plain-icon" aria-label=""><svg width="12" height="12"></svg></button>
    </div>
    <div class="course-card" data-course="操作系统">
      <span>操作系统</span><span>陈老师</span>
      <span class="course-menu el-dropdown-link active" aria-label="" aria-haspopup="menu">
        <svg width="12" height="12"></svg>...
      </span>
    </div>
  </div>
  <div id="out">none</div>
  <script>
    document.querySelectorAll('.tab').forEach((el) => el.addEventListener('click', () => {
      document.getElementById('tab-out').innerText = el.dataset.tab;
      document.querySelectorAll('.tab').forEach((tab) => {
        tab.setAttribute('aria-selected', tab === el ? 'true' : 'false');
      });
    }));
    document.querySelectorAll('.course-card').forEach((el) => el.addEventListener('click', () => {
      document.getElementById('out').innerText = 'selected:' + el.dataset.course;
    }));
    document.querySelectorAll('.icon-btn').forEach((el) => el.addEventListener('click', (event) => {
      event.stopPropagation();
      document.getElementById('out').innerText = 'btn:' + el.parentElement.dataset.course;
    }));
    document.querySelectorAll('.plain-icon').forEach((el) =>
      el.addEventListener('click', (event) => {
        event.stopPropagation();
        document.getElementById('out').innerText =
          'plain:' + el.closest('.plain-card').dataset.course;
      })
    );
    document.querySelectorAll('.course-menu').forEach((el) =>
      el.addEventListener('click', (event) => {
        event.stopPropagation();
        document.getElementById('out').innerText =
          'menu:' + el.closest('.course-card').dataset.course;
      })
    );
  </script>
</body>
</html>
"""


def test_snapshot_labels_pointer_cards_and_tabs(browser_page: tuple[Page, Path]) -> None:
    page, session_dir = browser_page
    page.set_content(_COURSE_FIXTURE)
    driver = _driver(page, session_dir)

    snapshot = driver.snapshot()
    assert snapshot["frame_id"] == "f0"
    assert snapshot["frame_count"] == 1
    elements = snapshot["elements"]

    logbook = _element(snapshot, role="tab", name="学习日志")
    assert logbook.get("selected") is True
    notice = _element(snapshot, role="clickable", name="公告")
    _element(snapshot, role="clickable", name="成绩单")
    assembly = next(element for element in elements if "汇编程序设计" in element["name"])
    assert assembly["role"] == "clickable"
    assert "华蓓" in assembly["name"]
    data_structure = _element(snapshot, role="clickable", name="数据结构")
    anonymous_icon = _element(snapshot, role="button", name="")
    assert "数据结构" not in anonymous_icon["name"]
    plain_button = _element(snapshot, role="button", name="概率论")
    os_card = next(
        element
        for element in elements
        if element["role"] == "clickable" and "操作系统" in element["name"]
    )
    menu = next(element for element in elements if element.get("haspopup") is True)
    assert menu["role"] == "button"
    assert menu["name"] == "菜单"
    assert "操作系统" not in menu["name"]
    assert sum("操作系统" in element["name"] for element in elements) == 1

    driver.click(ref=str(assembly["ref"]))
    assert (
        driver.evaluate("document.getElementById('out').innerText")["result"]
        == "selected:汇编程序设计"
    )
    driver.click(ref=str(data_structure["ref"]))
    assert (
        driver.evaluate("document.getElementById('out').innerText")["result"] == "selected:数据结构"
    )
    driver.click(ref=str(plain_button["ref"]))
    assert driver.evaluate("document.getElementById('out').innerText")["result"] == "plain:概率论"
    driver.click(ref=str(os_card["ref"]))
    assert (
        driver.evaluate("document.getElementById('out').innerText")["result"] == "selected:操作系统"
    )
    driver.click(ref=str(menu["ref"]))
    assert driver.evaluate("document.getElementById('out').innerText")["result"] == "menu:操作系统"
    driver.click(ref=str(notice["ref"]))
    assert driver.evaluate("document.getElementById('tab-out').innerText")["result"] == "公告"

    after = driver.snapshot()
    assert _element(after, role="clickable", name="公告").get("selected") is True
    assert "selected" not in _element(after, role="tab", name="学习日志")


def test_snapshot_selector_grep_and_limits(browser_page: tuple[Page, Path]) -> None:
    page, session_dir = browser_page
    long_paragraph = "这是一段不会在截断测试中完整显示的长文本。" * 8
    page.set_content(
        "<!doctype html><html><head><title>成绩页</title></head><body>"
        "<h1>成绩单</h1><p>2026 年秋季学期</p>"
        "<div id='grades'><h2>期中成绩</h2><p>高等数学 92 分</p>"
        "<p>期末 96 分</p><button class='grade-action'>查看详情</button></div>"
        "<div id='notices'><p>暂无公告</p><p>Final EXAM schedule</p>"
        "<button class='notice-action'>返回课程</button></div>"
        f"<p id='long'>{long_paragraph}</p></body></html>"
    )
    driver = _driver(page, session_dir)

    default = driver.snapshot()
    assert default["filters"] == {
        "selector": None,
        "grep": None,
        "max_chars": 12000,
        "max_elements": 300,
    }
    assert "grep_matches" not in default
    assert default["frame_visible"] is True
    assert default["frame_in_viewport"] is True
    assert "期末 96 分" in default["text"]
    assert [element["name"] for element in default["elements"]] == ["查看详情", "返回课程"]

    scoped = driver.snapshot(selector="#grades")
    assert "高等数学 92 分" in scoped["text"]
    assert "暂无公告" not in scoped["text"]
    assert [element["name"] for element in scoped["elements"]] == ["查看详情"]
    assert scoped["filters"]["selector"] == "#grades"
    assert (
        driver.evaluate(
            "document.querySelector('.notice-action').hasAttribute('data-yt-hw-free-ref')"
        )["result"]
        is False
    )
    assert (
        driver.evaluate(
            "document.querySelector('.grade-action').hasAttribute('data-yt-hw-free-ref')"
        )["result"]
        is True
    )
    only_root = driver.snapshot(selector="button.grade-action")
    assert [element["name"] for element in only_root["elements"]] == ["查看详情"]
    assert only_root["text"] == "查看详情"

    grep_lines = driver.snapshot(grep="期末")
    assert grep_lines["text"] == "期末 96 分"
    assert grep_lines["grep_matches"] == 1
    assert grep_lines["elements"] == []
    assert grep_lines["filters"]["grep"] == "期末"
    grep_elements = driver.snapshot(grep="查看")
    assert grep_elements["text"] == "查看详情"
    assert grep_elements["grep_matches"] == 1
    assert [element["name"] for element in grep_elements["elements"]] == ["查看详情"]
    assert driver.snapshot(grep="exam")["text"] == "Final EXAM schedule"
    combined = driver.snapshot(selector="#notices", grep="EXAM")
    assert combined["text"] == "Final EXAM schedule"
    assert combined["elements"] == []
    assert combined["grep_matches"] == 1
    empty = driver.snapshot(grep="不存在的关键词")
    assert empty["text"] == ""
    assert empty["grep_matches"] == 0
    assert empty["elements"] == []

    short = driver.snapshot(max_chars=100)
    assert len(short["text"]) == 100
    assert short["text_truncated"] is True
    assert short["filters"]["max_chars"] == 100
    few = driver.snapshot(max_elements=1)
    assert [element["name"] for element in few["elements"]] == ["查看详情"]
    assert few["elements_truncated"] is True
    assert (
        driver.evaluate(
            "document.querySelector('.notice-action').hasAttribute('data-yt-hw-free-ref')"
        )["result"]
        is False
    )
    two = driver.snapshot(max_elements=2)
    assert len(two["elements"]) == 2
    assert two["elements_truncated"] is False

    with pytest.raises(FreeModeError, match="没有匹配"):
        driver.snapshot(selector="#does-not-exist")
    with pytest.raises(FreeModeError, match="CSS"):
        driver.snapshot(selector="#grades[")
    with pytest.raises(FreeModeError, match="max-chars"):
        driver.snapshot(max_chars=50)
    with pytest.raises(FreeModeError, match="max-elements"):
        driver.snapshot(max_elements=0)
    with pytest.raises(FreeModeError, match="grep"):
        driver.snapshot(grep="   ")
    with pytest.raises(FreeModeError, match="selector"):
        driver.snapshot(selector="  ")


def test_snapshot_reports_only_visible_human_attention(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    driver = _driver(page, session_dir)

    page.set_content(
        "<!doctype html><html><body>"
        "<div class='captcha-box' style='position:fixed; inset:0; background:white'>"
        "<p>请完成安全验证</p><p>拖动下方滑块完成拼图</p>"
        "<div class='captcha-slider'>向右滑动</div></div></body></html>"
    )
    verification = driver.snapshot()
    assert verification["needs_human"] is True
    assert [item["kind"] for item in verification["attention"]] == ["verification"]
    assert any(
        "请完成安全验证" in evidence for evidence in verification["attention"][0]["evidence"]
    )
    assert "暂停" in verification["attention_hint"]
    filtered = driver.snapshot(grep="不会匹配的文本")
    assert filtered["text"] == ""
    assert filtered["needs_human"] is True

    page.set_content(
        "<!doctype html><html><body>"
        "<input type='password' aria-label='密码'><button>登录</button></body></html>"
    )
    login = driver.snapshot()
    assert login["needs_human"] is True
    assert [item["kind"] for item in login["attention"]] == ["login"]

    page.set_content("<!doctype html><html><body><p>操作过于频繁，请稍后再试</p></body></html>")
    risk = driver.snapshot()
    assert risk["needs_human"] is True
    assert [item["kind"] for item in risk["attention"]] == ["risk_control"]

    page.set_content(
        "<!doctype html><html><body>"
        "<p>本章讨论验证码的设计与安全，但不包含任何验证挑战。</p></body></html>"
    )
    ordinary = driver.snapshot()
    assert "needs_human" not in ordinary
    assert "attention" not in ordinary
    assert "attention_hint" not in ordinary

    page.set_content(
        "<!doctype html><html><body><p>正常页面</p>"
        "<div style='position:absolute; top:-2000px'>请完成安全验证</div></body></html>"
    )
    offscreen = driver.snapshot()
    assert "请完成安全验证" in offscreen["text"]
    assert "needs_human" not in offscreen


_FRAME_FIXTURE = """<!doctype html>
<html>
<head><title>Outer</title></head>
<body>
  <button id="outer">外层按钮</button>
  <iframe id="lesson" name="lesson" srcdoc="
    <html><head><title>Inner</title></head><body>
      <h1>帧内正文</h1>
      <button id='inner' onclick='this.textContent=`clicked-in-frame`'>帧内按钮</button>
      <input id='field' aria-label='帧内输入'>
    </body></html>">
  </iframe>
</body>
</html>
"""


def test_frames_switch_snapshot_and_ref_actions(browser_page: tuple[Page, Path]) -> None:
    page, session_dir = browser_page
    page.set_content(_FRAME_FIXTURE)
    driver = _driver(page, session_dir)

    main_snapshot = driver.snapshot()
    assert main_snapshot["tab_id"] == "t1"
    assert main_snapshot["frame_id"] == "f0"
    assert main_snapshot["frame_count"] == 2
    _element(main_snapshot, role="button", name="外层按钮")

    frames = driver.frames()
    assert frames["active_frame_id"] == "f0"
    assert frames["tab_id"] == "t1"
    main_frame = frames["frames"][0]
    child = frames["frames"][1]
    assert main_frame["is_main"] is True and main_frame["parent_frame_id"] is None
    assert child["frame_id"] == "f1"
    assert child["name"] == "lesson"
    assert child["parent_frame_id"] == "f0"
    assert child["is_main"] is False
    assert child["accessible"] is True
    assert child["visible"] is True
    assert child["in_viewport"] is True
    assert child["url"] == "about:srcdoc"

    switched = driver.switch_frame("f1")
    assert switched == {
        "switched": True,
        "frame_id": "f1",
        "frame_url": "about:srcdoc",
        "tab_id": "t1",
    }
    inner = driver.snapshot()
    assert inner["url"] == page.url
    assert inner["frame_id"] == "f1"
    assert inner["frame_url"] == "about:srcdoc"
    assert "帧内正文" in inner["text"]
    inner_button = _element(inner, role="button", name="帧内按钮")
    driver.click(ref=str(inner_button["ref"]))
    assert (
        driver.evaluate("document.getElementById('inner').textContent")["result"]
        == "clicked-in-frame"
    )
    field = _element(driver.snapshot(), role="textbox", name="帧内输入")
    driver.fill(str(field["ref"]), "内层输入")
    assert _element(driver.snapshot(), role="textbox", name="帧内输入").get("value") == "内层输入"
    assert driver.wait(selector="#inner", timeout_ms=2000)["condition"] == "selector"

    assert driver.switch_frame("f0")["frame_id"] == "f0"
    assert driver.snapshot()["frame_id"] == "f0"
    _element(driver.snapshot(), role="button", name="外层按钮")
    with pytest.raises(FreeModeError, match="frame ID"):
        driver.switch_frame("not-a-frame")
    with pytest.raises(FreeModeError, match="找不到 frame"):
        driver.switch_frame("f9")


def test_frames_marks_offscreen_iframe_as_not_in_viewport(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    page.set_content(
        "<!doctype html><html><body>"
        "<button>主按钮</button>"
        "<iframe name='hidden-slider' style='position:absolute; top:-1000000px; left:0' "
        "srcdoc='<p>请完成安全验证</p>'></iframe>"
        "</body></html>"
    )
    driver = _driver(page, session_dir)

    frames = {frame["name"]: frame for frame in driver.frames()["frames"]}
    hidden = frames["hidden-slider"]
    assert hidden["frame_id"] == "f1"
    assert hidden["accessible"] is True
    assert hidden["visible"] is True
    assert hidden["in_viewport"] is False
    assert frames[""]["in_viewport"] is True

    # The metadata is only a geometric hint; switching is still explicit and
    # the frame content remains readable for diagnosis without treating it as
    # a visible challenge.
    driver.switch_frame("f1")
    hidden_snapshot = driver.snapshot()
    assert "请完成安全验证" in hidden_snapshot["text"]
    assert hidden_snapshot["frame_visible"] is True
    assert hidden_snapshot["frame_in_viewport"] is False
    assert "needs_human" not in hidden_snapshot


def test_top_level_navigation_from_iframe_resets_active_frame(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    notice_url = "https://free.test.invalid/notice"
    page.route(
        notice_url,
        lambda route: route.fulfill(
            status=200,
            content_type="text/html; charset=utf-8",
            body="<title>公告</title><body><h1>暂无公告</h1></body>",
        ),
    )
    try:
        page.set_content(
            "<!doctype html><html><body>"
            "<iframe name='studycontent' srcdoc=\""
            "<a id='top-link' href='https://free.test.invalid/notice' target='_top'>公告</a>"
            '"></iframe></body></html>'
        )
        driver = _driver(page, session_dir)
        driver.switch_frame("f1")
        inner = driver.snapshot()
        assert inner["frame_id"] == "f1"
        link = _element(inner, role="link", name="公告")

        result = driver.click(ref=str(link["ref"]))

        assert result["clicked"] is True
        assert result.get("frame_reset") is True
        page.wait_for_url(notice_url)
        after = driver.snapshot()
        assert after["url"] == notice_url
        assert after["frame_id"] == "f0"
        assert "暂无公告" in after["text"]
    finally:
        page.unroute(notice_url)


def test_click_detects_new_tab_and_tab_switch_round_trip(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    for extra in page.context.pages:
        if extra is not page:
            extra.close()
    try:
        page.set_content(
            "<!doctype html><html><head><title>原页</title></head><body>"
            "<div id='state'>原页</div>"
            "<button onclick=\"window.open('about:blank', '_blank')\">打开新标签页</button>"
            "</body></html>"
        )
        driver = _driver(page, session_dir)

        initial = driver.tabs()
        assert initial["tabs"] == [
            {"tab_id": "t1", "title": "原页", "url": page.url, "active": True}
        ]
        assert initial["active_tab_id"] == "t1"
        assert driver.drain_new_tabs() == []

        button = _element(driver.snapshot(), role="button", name="打开新标签页")
        driver.click(ref=str(button["ref"]))
        new_tabs = driver.drain_new_tabs()
        assert len(new_tabs) == 1
        assert new_tabs[0]["tab_id"] == "t2"
        assert new_tabs[0]["url"] == "about:blank"
        assert driver.drain_new_tabs() == []

        tabs = driver.tabs()
        assert tabs["active_tab_id"] == "t1"
        assert [(tab["tab_id"], tab["active"]) for tab in tabs["tabs"]] == [
            ("t1", True),
            ("t2", False),
        ]
        assert "原页" in driver.snapshot()["text"]

        switched = driver.switch_tab("t2")
        assert switched["switched"] is True
        assert switched["tab_id"] == "t2"
        assert switched["url"] == "about:blank"
        assert driver.evaluate("document.title = '公告'")["result"] == "公告"
        new_tab_snapshot = driver.snapshot()
        assert new_tab_snapshot["tab_id"] == "t2"
        assert new_tab_snapshot["frame_id"] == "f0"
        assert new_tab_snapshot["tab_id"] == driver.tabs()["active_tab_id"]
        titles = {tab["tab_id"]: tab["title"] for tab in driver.tabs()["tabs"]}
        assert titles == {"t1": "原页", "t2": "公告"}

        assert driver.switch_tab("t1")["tab_id"] == "t1"
        assert "原页" in driver.snapshot()["text"]
        for extra in page.context.pages:
            if extra is not page:
                extra.close()
        assert [tab["tab_id"] for tab in driver.tabs()["tabs"]] == ["t1"]
        with pytest.raises(FreeModeError, match="找不到标签页"):
            driver.switch_tab("t2")
        with pytest.raises(FreeModeError, match="标签页 ID"):
            driver.switch_tab("not-a-tab")
    finally:
        for extra in page.context.pages:
            if extra is not page:
                extra.close()


def test_stale_refs_fail_fast_after_navigation_and_resnapshot(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    lesson_url = "https://free.test.invalid/lesson-stale"

    def route_handler(route: Any) -> None:
        route.fulfill(
            status=200,
            content_type="text/html; charset=utf-8",
            body="<html><head><title>第二页</title></head><body>"
            "<h1>第二页</h1><button onclick=\"this.textContent='已完成'\">继续</button>"
            "</body></html>",
        )

    page.route(lesson_url, route_handler)
    try:
        page.set_content(
            "<!doctype html><html><head><title>第一页</title></head><body>"
            "<h1>第一页</h1>"
            f"<a id='go' href='{lesson_url}'>进入课程</a>"
            "<button id='old'>旧按钮</button>"
            "</body></html>"
        )
        driver = _driver(page, session_dir)
        first = driver.snapshot()
        link = _element(first, role="link", name="进入课程")
        old_button = _element(first, role="button", name="旧按钮")

        result = driver.click(ref=str(link["ref"]))
        assert result["navigated"] is True
        assert result["page_changed"] is True
        assert result["url_before"] != result["url_after"]
        assert result["url_after"] == lesson_url
        assert "页面已变化" in str(result["refs_hint"])

        started = time.monotonic()
        with pytest.raises(FreeModeError, match="页面已变化"):
            driver.click(ref=str(link["ref"]))
        assert time.monotonic() - started < 1.0
        started = time.monotonic()
        with pytest.raises(FreeModeError, match="页面已变化"):
            driver.click(ref=str(old_button["ref"]))
        assert time.monotonic() - started < 1.0
        started = time.monotonic()
        with pytest.raises(FreeModeError, match="不存在或已失效"):
            driver.click(ref="e999")
        assert time.monotonic() - started < 1.0

        second = driver.snapshot()
        assert second["url"] == lesson_url
        assert second["frame_id"] == "f0"
        cont = _element(second, role="button", name="继续")
        page.evaluate("document.querySelector('button').remove()")
        started = time.monotonic()
        with pytest.raises(FreeModeError, match="不存在或已失效"):
            driver.click(ref=str(cont["ref"]))
        assert time.monotonic() - started < 1.0

        page.set_content(
            "<!doctype html><html><body><button id='fresh'>新按钮</button></body></html>"
        )
        driver.snapshot()
        started = time.monotonic()
        with pytest.raises(FreeModeError, match="不在当前快照"):
            driver.click(ref=str(cont["ref"]))
        assert time.monotonic() - started < 1.0
    finally:
        page.unroute(lesson_url)


def test_click_text_clicks_cards_and_rejects_plain_or_disabled_text(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    page.set_content(
        "<!doctype html><html><head><title>卡片页</title>"
        "<style>.lesson-cardS{padding:12px;border:1px solid #ddd;margin:8px 0}</style>"
        "</head><body>"
        "<div class='lesson-cardS'><div class='lesson-title'>离散数学</div></div>"
        "<p id='plain'>仅文本段落内容</p>"
        "<button id='disabled' disabled>禁用按钮</button>"
        "<div id='out'>未点击</div>"
        "<script>"
        "document.querySelector('.lesson-cardS').addEventListener('click', () => {"
        "  document.getElementById('out').innerText = 'card:离散数学';"
        "});"
        "</script>"
        "</body></html>"
    )
    driver = _driver(page, session_dir)

    hit = driver.snapshot(grep="离散数学")
    card_hits = [entry for entry in hit["text_hits"] if entry["text"] == "离散数学"]
    assert card_hits
    assert any(entry["clickable"] is True and entry["ref"] for entry in card_hits)
    assert "click --text" in hit["grep_hint"]

    plain = driver.snapshot(grep="仅文本段落内容")
    assert plain["text_hits"] == [{"text": "仅文本段落内容", "clickable": False, "ref": None}]
    assert "不可点击" in plain["grep_hint"]
    assert "shot" in plain["grep_hint"]

    clicked = driver.click(text="离散数学")
    assert clicked["clicked"] is True
    assert clicked["text"] == "离散数学"
    assert clicked["navigated"] is False
    assert clicked["page_changed"] is False
    assert clicked["url_before"] == clicked["url_after"]
    assert page.evaluate("document.getElementById('out').innerText") == "card:离散数学"

    started = time.monotonic()
    with pytest.raises(FreeModeError, match="不可点击") as plain_error:
        driver.click(text="仅文本段落内容")
    assert "shot" in str(plain_error.value)
    assert "坐标" in str(plain_error.value)
    assert time.monotonic() - started < 1.0
    assert page.evaluate("document.getElementById('out').innerText") == "card:离散数学"

    with pytest.raises(FreeModeError, match="disabled"):
        driver.click(text="禁用按钮")
    with pytest.raises(FreeModeError, match="未找到文本"):
        driver.click(text="根本不存在的文本")
    with pytest.raises(FreeModeError, match="不能为空"):
        driver.click(text="   ")


def test_snapshot_ready_loading_wait_and_canvas_hints(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    page.set_content(
        "<!doctype html><html><head><title>加载页</title></head><body>"
        "<div id='loading-overlay' class='loading-overlay' "
        "style='position:fixed;inset:0'>加载中</div>"
        "<h1>加载完成后可见</h1>"
        "<script>setTimeout(() => {"
        "  const el = document.getElementById('loading-overlay');"
        "  if (el) el.remove();"
        "}, 400);</script>"
        "</body></html>"
    )
    driver = _driver(page, session_dir)
    loading = driver.snapshot()
    assert loading["ready"] is False
    assert loading["loading"] is True
    assert loading["ready_state"] in {"complete", "loading"}
    assert "wait --ready" in loading["ready_hint"]
    assert loading["canvas_detected"] is False
    assert loading["canvas_count"] == 0
    assert "canvas_hint" not in loading

    waited = driver.wait(ready=True, timeout_ms=5000)
    assert waited["waited"] is True
    assert waited["condition"] == "ready"
    ready = driver.snapshot()
    assert ready["ready"] is True
    assert ready["loading"] is False
    assert "ready_hint" not in ready

    page.set_content(
        "<!doctype html><html><head><title>画布页</title></head><body>"
        "<canvas id='graph' width='240' height='120'></canvas>"
        "<button>查看图谱</button></body></html>"
    )
    canvas = driver.snapshot()
    assert canvas["ready"] is True
    assert canvas["canvas_detected"] is True
    assert canvas["canvas_count"] == 1
    assert "shot" in canvas["canvas_hint"]
    assert "画布" in canvas["canvas_hint"]


def test_nested_frames_report_depth_and_switch_by_name_or_url(
    browser_page: tuple[Page, Path],
) -> None:
    page, session_dir = browser_page
    page.set_content(
        "<!doctype html><html><head><title>嵌套框架</title></head><body>"
        "<h1>外层</h1>"
        "<iframe name='outer-frame' srcdoc=\"<body><p>外层内嵌</p>"
        "<iframe name='inner-frame' srcdoc='<body><button>深层按钮</button></body>'>"
        '</iframe></body>"></iframe>'
        "</body></html>"
    )
    driver = _driver(page, session_dir)
    listing = driver.frames()
    assert listing["active_frame_id"] == "f0"
    entries = {entry["name"] or "main": entry for entry in listing["frames"]}
    assert entries["main"]["depth"] == 0
    assert entries["outer-frame"]["depth"] == 1
    assert entries["outer-frame"]["parent_frame_id"] == entries["main"]["frame_id"]
    assert entries["inner-frame"]["depth"] == 2
    assert entries["inner-frame"]["parent_frame_id"] == entries["outer-frame"]["frame_id"]

    switched = driver.switch_frame("inner-frame")
    assert switched["frame_id"] == entries["inner-frame"]["frame_id"]
    inner = driver.snapshot()
    assert inner["frame_id"] == entries["inner-frame"]["frame_id"]
    _element(inner, role="button", name="深层按钮")

    with pytest.raises(FreeModeError, match="多个 frame"):
        driver.switch_frame("about:srcdoc")

    outer = driver.switch_frame("outer-frame")
    assert outer["frame_id"] == entries["outer-frame"]["frame_id"]
    assert "外层内嵌" in driver.snapshot()["text"]
    with pytest.raises(FreeModeError, match="找不到 frame"):
        driver.switch_frame("missing-frame")
    assert driver.switch_frame("f0")["frame_id"] == "f0"
