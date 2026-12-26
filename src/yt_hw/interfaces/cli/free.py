"""``yt-hw free``: the unrestricted page-execution plane.

These commands deliberately avoid the default homework pipeline: no policy
gate, no proposals, no attempt ledger, no confirmation and no reconciliation.
They open a dedicated visible browser and expose page-agnostic primitives for
an Agent acting on the user's explicit instructions.
"""

from __future__ import annotations

import json
from typing import Any

import typer

from yt_hw.adapters.free.client import (
    call_free_operation,
    close_free_session,
    free_session_status,
    open_free_session,
)
from yt_hw.adapters.free.driver import (
    SNAPSHOT_MAX_CHARS,
    SNAPSHOT_MAX_ELEMENTS,
    SNAPSHOT_MIN_CHARS,
    SNAPSHOT_MIN_ELEMENTS,
)
from yt_hw.config import load_config
from yt_hw.interfaces.cli.support import echo_json, execute

free_app = typer.Typer(
    help="自由模式：可见浏览器 + 通用页面原语；没有策略闸门、确认与自动对账",
    no_args_is_help=True,
)

_JSON_HELP = "输出 JSON"

_FOLLOW_UP_HINTS = ("new_tabs_hint", "refs_hint", "frame_reset_hint", "frames_hint")


def _perform(
    op: str,
    args: dict[str, Any],
    json_mode: bool,
    human: Any,
) -> int:
    result = call_free_operation(load_config().paths, op, args)
    if json_mode:
        echo_json(result)
    else:
        human(result)
        for key in _FOLLOW_UP_HINTS:
            hint = result.get(key)
            if isinstance(hint, str) and hint.strip():
                typer.echo(hint)
    return 0


def _drop_none(args: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in args.items() if value is not None}


@free_app.command("open")
def free_open(json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP)) -> None:
    """启动可见浏览器窗口的自由模式会话（复用默认登录 profile，受跨进程锁保护）。"""

    def action() -> int:
        result = open_free_session(load_config())
        if json_mode:
            echo_json(result)
        elif result.get("already_open"):
            typer.echo(f"自由模式会话已在运行：{result.get('session_id')}")
        else:
            typer.echo(f"已打开自由模式可见浏览器会话：{result.get('session_id')}")
            typer.echo("若尚未登录，请在该窗口内本人扫码；本工具不处理验证码。")
            typer.echo("自由模式没有策略闸门与自动对账；提交由你授权，后果由你负责。")
        return 0

    execute(json_mode, action)


@free_app.command("close")
def free_close(json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP)) -> None:
    """关闭自由模式会话及其可见浏览器窗口。"""

    def action() -> int:
        result = close_free_session(load_config().paths)
        if json_mode:
            echo_json(result)
        elif result.get("closed"):
            typer.echo(f"已关闭自由模式会话：{result.get('session_id')}")
        else:
            typer.echo("没有活动的自由模式会话。")
        return 0

    execute(json_mode, action)


@free_app.command("status")
def free_status(json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP)) -> None:
    """查看自由模式会话是否在运行（只读）。

    如果会话正忙（例如在等待页面文本），这里会返回 busy=true 而不是误报已关闭。
    """

    def action() -> int:
        result = free_session_status(load_config().paths)
        if json_mode:
            echo_json(result)
        elif not result.get("open"):
            typer.echo("没有活动的自由模式会话。")
        elif result.get("busy"):
            typer.echo(f"自由模式会话在运行（正忙或暂未响应）：{result.get('session_id')}")
        else:
            typer.echo(f"自由模式会话在运行：{result.get('session_id')}")
            if result.get("url"):
                typer.echo(f"当前页面：{result.get('url')}")
        return 0

    execute(json_mode, action)


@free_app.command("tabs")
def free_tabs(json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP)) -> None:
    """列出会话中的标签页（只读）；新标签页不会自动切换。"""

    def render(result: dict[str, Any]) -> None:
        tabs = result.get("tabs")
        if not isinstance(tabs, list) or not tabs:
            typer.echo("没有可用标签页。")
            return
        for tab in tabs:
            if not isinstance(tab, dict):
                continue
            marker = "* " if tab.get("active") else "  "
            title = tab.get("title") or "（无标题）"
            typer.echo(f"{marker}{tab.get('tab_id')}  {title}  {tab.get('url', '')}")

    def action() -> int:
        return _perform("tabs", {}, json_mode, render)

    execute(json_mode, action)


@free_app.command("tab")
def free_tab(
    tab_id: str = typer.Argument(..., help="要切换到的标签页 ID，例如 t2；先运行 free tabs 查看"),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """切换当前操作的标签页；不会自动跟随新标签页。"""

    def render(result: dict[str, Any]) -> None:
        typer.echo(f"已切换到标签页 {result.get('tab_id')}：{result.get('url', '')}")
        if result.get("title"):
            typer.echo(f"标题: {result['title']}")

    def action() -> int:
        return _perform("tab", {"tab_id": tab_id}, json_mode, render)

    execute(json_mode, action)


@free_app.command("frames")
def free_frames(json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP)) -> None:
    """列出当前标签页的所有 frame（含 iframe），以及当前 frame。"""

    def render(result: dict[str, Any]) -> None:
        frames = result.get("frames")
        if not isinstance(frames, list) or not frames:
            typer.echo("没有可用 frame。")
            return
        for frame in frames:
            if not isinstance(frame, dict):
                continue
            marker = "* " if frame.get("frame_id") == result.get("active_frame_id") else "  "
            bits = [f"{marker}{frame.get('frame_id')}"]
            if frame.get("is_main"):
                bits.append("[main]")
            if frame.get("name"):
                bits.append(str(frame["name"]))
            if not frame.get("in_viewport"):
                bits.append("不在视口")
            if not frame.get("accessible"):
                bits.append("不可访问")
            bits.append(str(frame.get("url", "")))
            typer.echo("  " + "  ".join(bits))

    def action() -> int:
        return _perform("frames", {}, json_mode, render)

    execute(json_mode, action)


@free_app.command("frame")
def free_frame(
    frame_id: str = typer.Argument(
        ..., help="要切换到的 frame ID，例如 f1；先运行 free frames 查看"
    ),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """切换当前 frame；随后 snapshot、eval、click --ref 等作用于该 frame。"""

    def render(result: dict[str, Any]) -> None:
        typer.echo(f"已切换到 frame {result.get('frame_id')}：{result.get('frame_url', '')}")

    def action() -> int:
        return _perform("frame", {"frame_id": frame_id}, json_mode, render)

    execute(json_mode, action)


@free_app.command("snapshot")
def free_snapshot(
    selector: str | None = typer.Option(
        None, "--selector", help="只读取当前 frame 中匹配该 CSS 选择器的子树"
    ),
    grep: str | None = typer.Option(
        None, "--grep", help="只保留包含该文本的行和元素（不区分大小写）"
    ),
    max_chars: int | None = typer.Option(
        None,
        "--max-chars",
        min=SNAPSHOT_MIN_CHARS,
        max=SNAPSHOT_MAX_CHARS,
        help="文本最大字符数（默认 12000）",
    ),
    max_elements: int | None = typer.Option(
        None,
        "--max-elements",
        min=SNAPSHOT_MIN_ELEMENTS,
        max=SNAPSHOT_MAX_ELEMENTS,
        help="元素引用最大个数（默认 300）",
    ),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """读取当前标签页/当前 frame：URL、标题、可见文本和带 eN 引用的可交互元素。"""

    def render(result: dict[str, Any]) -> None:
        filters = result.get("filters")
        if isinstance(filters, dict):
            bits: list[str] = []
            if filters.get("selector"):
                bits.append(f"selector={filters['selector']}")
            if filters.get("grep"):
                bits.append(f"grep={filters['grep']}")
            if filters.get("max_chars") != SNAPSHOT_MAX_CHARS:
                bits.append(f"max_chars={filters.get('max_chars')}")
            if filters.get("max_elements") != SNAPSHOT_MAX_ELEMENTS:
                bits.append(f"max_elements={filters.get('max_elements')}")
            if bits:
                typer.echo("过滤: " + "，".join(str(bit) for bit in bits))
        if isinstance(result.get("grep_matches"), int):
            typer.echo(f"grep 匹配行: {result['grep_matches']}")
        typer.echo(f"URL: {result.get('url', '')}")
        if result.get("ready") is False or result.get("loading"):
            typer.echo(
                f"页面状态: {result.get('ready_state', 'loading')}"
                f"（加载中: {bool(result.get('loading'))}）"
            )
            if result.get("ready_hint"):
                typer.echo(str(result["ready_hint"]))
        if result.get("canvas_detected"):
            typer.echo(f"画布: 检测到 {result.get('canvas_count', 0)} 个 canvas")
            if result.get("canvas_hint"):
                typer.echo(str(result["canvas_hint"]))
        if result.get("frame_id") and (
            result.get("frame_id") != "f0" or int(result.get("frame_count") or 1) > 1
        ):
            typer.echo(f"Frame: {result.get('frame_id')}（共 {result.get('frame_count')} 个）")
        attention = result.get("attention")
        if isinstance(attention, list) and attention:
            typer.echo("需要人工处理：")
            for item in attention:
                if isinstance(item, dict):
                    typer.echo(f"- {item.get('message', '')}")
            if result.get("attention_hint"):
                typer.echo(str(result["attention_hint"]))
        typer.echo(f"标题: {result.get('title', '')}")
        text = result.get("text")
        if isinstance(text, str) and text:
            typer.echo("--- 文本 ---")
            typer.echo(text)
        text_hits = result.get("text_hits")
        if isinstance(text_hits, list) and text_hits:
            typer.echo("--- 文本匹配 ---")
            for hit in text_hits:
                if not isinstance(hit, dict):
                    continue
                if hit.get("clickable"):
                    marker = f"可点击（{hit.get('ref') or '卡片'}）"
                else:
                    marker = "不可点击（仅文本）"
                typer.echo(f"  [{marker}] {hit.get('text', '')}")
        if result.get("grep_hint"):
            typer.echo(str(result["grep_hint"]))
        elements = result.get("elements")
        if isinstance(elements, list) and elements:
            typer.echo("--- 元素 ---")
            for element in elements:
                if not isinstance(element, dict):
                    continue
                bits = [f"{element.get('ref')} [{element.get('role')}] {element.get('name', '')}"]
                if "value" in element:
                    bits.append(f"value={element['value']!r}")
                if element.get("checked") is True:
                    bits.append("checked")
                if element.get("selected") is True:
                    bits.append("selected")
                if element.get("expanded") is True:
                    bits.append("expanded")
                if element.get("haspopup") is True:
                    bits.append("haspopup")
                if element.get("disabled"):
                    bits.append("disabled")
                typer.echo("  " + " ".join(bits))
        elif result.get("elements_truncated"):
            typer.echo("（页面元素过多，已截断）")

    def action() -> int:
        args = _drop_none(
            {
                "selector": selector,
                "grep": grep,
                "max_chars": max_chars,
                "max_elements": max_elements,
            }
        )
        return _perform("snapshot", args, json_mode, render)

    execute(json_mode, action)


@free_app.command("shot")
def free_shot(
    full_page: bool = typer.Option(False, "--full-page", help="截取整个可滚动页面"),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """保存当前页面截图为 PNG（内容寻址到本机会话目录），返回路径与 sha256。"""

    def render(result: dict[str, Any]) -> None:
        typer.echo(f"截图已保存：{result.get('path')}")
        typer.echo(f"sha256: {result.get('sha256')}（{result.get('bytes')} 字节）")

    def action() -> int:
        return _perform("shot", {"full_page": full_page}, json_mode, render)

    execute(json_mode, action)


@free_app.command("click")
def free_click(
    ref: str | None = typer.Option(None, "--ref", help="snapshot 返回的元素引用，如 e3"),
    text: str | None = typer.Option(
        None,
        "--text",
        help="按可见文本点击可点击元素/卡片；匹配到的只是不可点击文本时会报错",
    ),
    x: int | None = typer.Option(None, "--x", help="坐标点击的横坐标"),
    y: int | None = typer.Option(None, "--y", help="坐标点击的纵坐标"),
    button: str = typer.Option("left", "--button", help="left、right 或 middle"),
    count: int = typer.Option(1, "--count", min=1, max=3, help="点击次数（1–3）"),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """点击页面元素（--ref）、按文本（--text）或坐标（--x、--y）。"""

    def render(result: dict[str, Any]) -> None:
        if result.get("text"):
            target = f"文本「{result['text']}」"
        elif result.get("ref"):
            target = f"元素 {result['ref']}"
        else:
            target = f"坐标 ({result.get('x')}, {result.get('y')})"
        typer.echo(f"已发送点击：{target}。请再用 snapshot 确认页面结果。")

    def action() -> int:
        args = _drop_none({"ref": ref, "text": text, "x": x, "y": y})
        args["button"] = button
        args["count"] = count
        return _perform("click", args, json_mode, render)

    execute(json_mode, action)


@free_app.command("fill")
def free_fill(
    ref: str = typer.Option(..., "--ref", help="snapshot 返回的元素引用"),
    text: str = typer.Option(..., "--text", help="要填入的文本（会替换原值）"),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """直接设置输入框/文本域的值（替换），随后请重新 snapshot 验证。"""

    def render(result: dict[str, Any]) -> None:
        typer.echo(f"已向 {result.get('ref')} 填入文本。请再用 snapshot 验证字段值。")

    def action() -> int:
        return _perform("fill", {"ref": ref, "text": text}, json_mode, render)

    execute(json_mode, action)


@free_app.command("type")
def free_type(
    ref: str = typer.Option(..., "--ref", help="snapshot 返回的元素引用"),
    text: str = typer.Option(..., "--text", help="逐字符输入的文本"),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """聚焦元素后逐字符输入（触发键盘事件；与 fill 的整值设置不同）。"""

    def render(result: dict[str, Any]) -> None:
        typer.echo(f"已向 {result.get('ref')} 逐字符输入。请再用 snapshot 验证字段值。")

    def action() -> int:
        return _perform("type", {"ref": ref, "text": text}, json_mode, render)

    execute(json_mode, action)


@free_app.command("press")
def free_press(
    key: str = typer.Option(..., "--key", help="按键名，如 Enter、Tab、Escape、Control+A"),
    ref: str | None = typer.Option(None, "--ref", help="聚焦到该元素后按键；省略则按当前焦点"),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """按下一个键（可选先聚焦某个元素）。"""

    def render(result: dict[str, Any]) -> None:
        typer.echo(f"已发送按键 {result.get('key')}。请再用 snapshot 确认页面结果。")

    def action() -> int:
        args = _drop_none({"key": key, "ref": ref})
        return _perform("press", args, json_mode, render)

    execute(json_mode, action)


@free_app.command("scroll")
def free_scroll(
    direction: str = typer.Option("down", "--direction", help="up、down、left 或 right"),
    amount: int = typer.Option(600, "--amount", min=1, max=20000, help="滚动像素"),
    ref: str | None = typer.Option(None, "--ref", help="滚动该元素内部；省略则滚动页面"),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """滚动页面或某个元素内部。"""

    def render(result: dict[str, Any]) -> None:
        typer.echo(
            f"已滚动 {result.get('direction')} {result.get('amount')} 像素。"
            "请再用 snapshot 或 shot 查看。"
        )

    def action() -> int:
        args = _drop_none({"direction": direction, "amount": amount, "ref": ref})
        return _perform("scroll", args, json_mode, render)

    execute(json_mode, action)


@free_app.command("wait")
def free_wait(
    ready: bool = typer.Option(
        False, "--ready", help="等到页面加载就绪（document.readyState 完成且无加载遮罩）"
    ),
    text: str | None = typer.Option(None, "--text", help="等到可见文本包含该子串"),
    selector: str | None = typer.Option(None, "--selector", help="等到 CSS 选择器可见"),
    url: str | None = typer.Option(None, "--url", help="等到当前 URL 包含该子串"),
    ms: int | None = typer.Option(None, "--ms", min=0, max=120000, help="固定等待毫秒数"),
    timeout_ms: int | None = typer.Option(
        None, "--timeout-ms", min=100, max=120000, help="条件等待的超时（默认 10000）"
    ),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """等待页面就绪（--ready）、条件（--text / --selector / --url）或固定时间（--ms）。"""

    def render(result: dict[str, Any]) -> None:
        if result.get("condition") == "ready":
            typer.echo(
                f"页面已就绪（{result.get('ready_state', 'complete')}）。请再用 snapshot 确认页面。"
            )
        else:
            typer.echo(f"等待完成（{result.get('condition')}）。请再用 snapshot 确认页面。")

    def action() -> int:
        args = _drop_none(
            {
                "ready": True if ready else None,
                "text": text,
                "selector": selector,
                "url": url,
                "ms": ms,
                "timeout_ms": timeout_ms,
            }
        )
        return _perform("wait", args, json_mode, render)

    execute(json_mode, action)


@free_app.command("goto")
def free_goto(
    url: str = typer.Option(..., "--url", help="要导航到的 http/https URL"),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """在当前标签页导航到 http/https URL。"""

    def render(result: dict[str, Any]) -> None:
        typer.echo(f"已导航：{result.get('url')}")
        if result.get("title"):
            typer.echo(f"标题: {result.get('title')}")

    def action() -> int:
        return _perform("goto", {"url": url}, json_mode, render)

    execute(json_mode, action)


@free_app.command("eval")
def free_eval(
    script: str = typer.Option(
        ..., "--script", help="在当前页面执行的 JavaScript 表达式或函数源码"
    ),
    json_mode: bool = typer.Option(False, "--json", help=_JSON_HELP),
) -> None:
    """在当前页面执行 JavaScript 并返回 JSON 可序列化的结果。"""

    def render(result: dict[str, Any]) -> None:
        typer.echo(json.dumps(result.get("result"), ensure_ascii=False, indent=2))

    def action() -> int:
        return _perform("eval", {"script": script}, json_mode, render)

    execute(json_mode, action)
