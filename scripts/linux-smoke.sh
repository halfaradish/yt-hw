#!/usr/bin/env bash
# Linux 冒烟：全程使用临时 YT_HW_HOME 与本机 127.0.0.1 夹具；不登录、不提交、不访问真实课程。
# 需要：uv、Playwright 自带 Chromium（uv run playwright install chromium）；可见桌面或 xvfb-run。
# 可选：YT_HW_SMOKE_REAL_FREE=1 时额外执行一次 `free open`（打开真实雨课堂首页后关闭；仍不登录/不提交）。
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! command -v uv >/dev/null 2>&1; then
  echo "smoke: 未找到 uv；请先按 docs/development.md 安装 uv。" >&2
  exit 1
fi

TMP="$(mktemp -d "${TMPDIR:-/tmp}/yt-hw-smoke.XXXXXX")"
cleanup() {
  case "$TMP" in
    */yt-hw-smoke.*)
      chmod -R u+rwX "$TMP" 2>/dev/null || true
      rm -rf -- "$TMP"
      ;;
  esac
}
trap cleanup EXIT

step() { printf '\n== %s\n' "$*"; }
fail() { printf 'smoke: 失败：%s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------------------
step "1/5 不可写 YT_HW_HOME（普通文件）：doctor 结构化报告与普通命令失败提示"
# ---------------------------------------------------------------------------
BAD_HOME="$TMP/not-a-directory"
printf 'not a directory\n' >"$BAD_HOME"
set +e
YT_HW_HOME="$BAD_HOME" YT_HW_HEADLESS=true uv run yt-hw doctor --json \
  >"$TMP/bad-doctor.json" 2>"$TMP/bad-doctor.err"
bad_doctor_rc=$?
YT_HW_HOME="$BAD_HOME" YT_HW_HEADLESS=true uv run yt-hw plan --json \
  >"$TMP/bad-plan.json" 2>"$TMP/bad-plan.err"
bad_plan_rc=$?
YT_HW_HOME="$BAD_HOME" YT_HW_HEADLESS=true uv run yt-hw free open --json \
  >"$TMP/bad-free.json" 2>"$TMP/bad-free.err"
bad_free_rc=$?
set -e

uv run python - "$TMP" "$bad_doctor_rc" "$bad_plan_rc" "$bad_free_rc" <<'PY'
import json
import pathlib
import sys

tmp = pathlib.Path(sys.argv[1])
doctor_rc, plan_rc, free_rc = map(int, sys.argv[2:5])


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"smoke: 失败：{message}")


def load(name: str):
    path = tmp / name
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        err = (tmp / name.replace(".json", ".err")).read_text(encoding="utf-8", errors="replace")
        raise SystemExit(f"smoke: 失败：{name} 为空或不是 JSON；stderr:\n{err}")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"smoke: 失败：{name} 不是合法 JSON：{exc}") from exc


doctor = load("bad-doctor.json")
check(doctor_rc == 1, f"doctor 应退出 1，实际 {doctor_rc}")
check(doctor.get("state_dir_writable") is False, "doctor 应报告 state_dir_writable=false")
error = doctor.get("state_dir_error") or ""
check("状态目录不可写" in error, f"state_dir_error 缺少“状态目录不可写”：{error!r}")
check("YT_HW_HOME" in error and "可写" in error, f"state_dir_error 缺少 YT_HW_HOME 提示：{error!r}")
check(doctor.get("database_ok") is False, "不可写目录下 database_ok 应为 false")
check(doctor.get("browser_ok") is False, "不可写目录下 browser_ok 应为 false")
check(doctor.get("session_ok") is False, "不可写目录下 session_ok 应为 false")
check(doctor.get("browser_channel_requested") == "auto", "browser_channel_requested 应为 auto")
check(
    doctor.get("browser_channel_resolved") in {None, "chrome", "chromium", "msedge"},
    "browser_channel_resolved 取值异常",
)
check(isinstance(doctor.get("playwright_chromium_available"), bool), "缺少 playwright 可用性字段")
check("playwright_chromium_path" in doctor, "缺少 playwright_chromium_path 字段")
check("display" in doctor and "wayland_display" in doctor, "缺少 display/wayland_display 字段")
check(doctor.get("profile_lock") is None, "不可写目录下 profile_lock 应为 null")
check("状态目录不可写" in (doctor.get("session_error") or ""), "session_error 应说明状态目录不可写")

for name, rc in (("bad-plan.json", plan_rc), ("bad-free.json", free_rc)):
    payload = load(name)
    check(rc == 1, f"{name} 应退出 1，实际 {rc}")
    check(payload.get("ok") is False, f"{name} 应返回 ok=false")
    err = payload.get("error") or {}
    check(err.get("type") == "ConfigError", f"{name} 错误类型应为 ConfigError，实际 {err.get('type')!r}")
    message = err.get("message") or ""
    check("状态目录不可写" in message, f"{name} 缺少“状态目录不可写”：{message!r}")
    check("YT_HW_HOME" in message, f"{name} 缺少 YT_HW_HOME 提示：{message!r}")

print("  不可写状态目录：doctor 结构化报告与 plan/free open 失败提示符合预期")
PY

# ---------------------------------------------------------------------------
step "2/5 可写临时 YT_HW_HOME：doctor --json（auto 自动选择）"
# ---------------------------------------------------------------------------
AUTO_HOME="$TMP/home-auto"
set +e
YT_HW_HOME="$AUTO_HOME" YT_HW_BROWSER_CHANNEL=auto uv run yt-hw doctor --json \
  >"$TMP/auto.json" 2>"$TMP/auto.err"
auto_rc=$?
set -e

uv run python - "$TMP/auto.json" "$auto_rc" "$TMP/auto.err" <<'PY'
import json
import os
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
rc = int(sys.argv[2])
err_path = pathlib.Path(sys.argv[3])


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"smoke: 失败：{message}")


text = path.read_text(encoding="utf-8")
if not text.strip():
    raise SystemExit(
        "smoke: 失败：doctor --json 未输出 JSON；stderr:\n"
        + err_path.read_text(encoding="utf-8", errors="replace")
    )
try:
    doc = json.loads(text)
except json.JSONDecodeError as exc:
    raise SystemExit(f"smoke: 失败：doctor --json 不是合法 JSON：{exc}") from exc

check(rc in (0, 1, 2), f"doctor 退出码应在 0/1/2，实际 {rc}")
check(doc.get("state_dir_writable") is True, "state_dir_writable 应为 true")
check(not doc.get("state_dir_error"), f"state_dir_error 应为空：{doc.get('state_dir_error')!r}")
check(doc.get("database_ok") is True, "database_ok 应为 true")
check(doc.get("browser_channel_requested") == "auto", "browser_channel_requested 应为 auto")
resolved = doc.get("browser_channel_resolved")
check(resolved in {"chrome", "msedge", "chromium"}, f"auto 应解析到已安装/自带浏览器，实际 {resolved!r}")
exe = doc.get("browser_executable")
check(isinstance(exe, str) and os.path.isfile(exe), f"browser_executable 不存在：{exe!r}")
pw_available = doc.get("playwright_chromium_available")
pw_path = doc.get("playwright_chromium_path")
check(pw_available is True, "需要 Playwright 自带 Chromium；请先运行 `uv run playwright install chromium`")
check(isinstance(pw_path, str) and os.path.isfile(pw_path), f"playwright_chromium_path 不存在：{pw_path!r}")
check("display" in doc and "wayland_display" in doc, "缺少 display/wayland_display 字段")
check("profile_lock" in doc, "缺少 profile_lock 字段")
if resolved == "chromium":
    check(exe == pw_path, "解析为 chromium 时 browser_executable 应等于 playwright_chromium_path")
if rc == 0:
    check(doc.get("browser_ok") is True and doc.get("session_ok") is True, "退出 0 需 browser_ok 与 session_ok")
elif rc == 2:
    check(doc.get("browser_ok") is True, "退出 2 时 browser_ok 应为 true")
    check(doc.get("session_ok") is False and doc.get("session_error"), "退出 2 时应说明登录态问题")
else:
    check(doc.get("browser_ok") is False, "退出 1 时 browser_ok 应为 false")
    check(doc.get("session_error"), "退出 1 时 session_error 应说明原因")

print(f"  doctor(auto)：exit={rc} resolved={resolved} executable={exe}")
PY

# ---------------------------------------------------------------------------
step "3/5 可写临时 YT_HW_HOME：doctor --json（YT_HW_BROWSER_CHANNEL=chromium 自带浏览器）"
# ---------------------------------------------------------------------------
CHROMIUM_HOME="$TMP/home-chromium"
set +e
YT_HW_HOME="$CHROMIUM_HOME" YT_HW_BROWSER_CHANNEL=chromium uv run yt-hw doctor --json \
  >"$TMP/chromium.json" 2>"$TMP/chromium.err"
chromium_rc=$?
set -e

uv run python - "$TMP/chromium.json" "$chromium_rc" "$TMP/chromium.err" <<'PY'
import json
import os
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
rc = int(sys.argv[2])
err_path = pathlib.Path(sys.argv[3])


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"smoke: 失败：{message}")


text = path.read_text(encoding="utf-8")
if not text.strip():
    raise SystemExit(
        "smoke: 失败：doctor --json 未输出 JSON；stderr:\n"
        + err_path.read_text(encoding="utf-8", errors="replace")
    )
try:
    doc = json.loads(text)
except json.JSONDecodeError as exc:
    raise SystemExit(f"smoke: 失败：doctor --json 不是合法 JSON：{exc}") from exc

check(rc in (0, 1, 2), f"doctor 退出码应在 0/1/2，实际 {rc}")
check(doc.get("state_dir_writable") is True, "state_dir_writable 应为 true")
check(doc.get("database_ok") is True, "database_ok 应为 true")
check(doc.get("browser_channel_requested") == "chromium", "browser_channel_requested 应为 chromium")
check(doc.get("browser_channel_resolved") == "chromium", "显式 chromium 只能解析到自带 Chromium")
pw_path = doc.get("playwright_chromium_path")
exe = doc.get("browser_executable")
check(doc.get("playwright_chromium_available") is True, "自带 Chromium 不可用")
check(isinstance(pw_path, str) and os.path.isfile(pw_path), f"playwright_chromium_path 不存在：{pw_path!r}")
check(exe == pw_path, f"chromium 可执行文件应等于自带路径：{exe!r} != {pw_path!r}")
if rc == 0:
    check(doc.get("browser_ok") is True and doc.get("session_ok") is True, "退出 0 需 browser_ok 与 session_ok")
elif rc == 2:
    check(doc.get("browser_ok") is True, "退出 2 时 browser_ok 应为 true")
    check(doc.get("session_ok") is False and doc.get("session_error"), "退出 2 时应说明登录态问题")
else:
    check(doc.get("browser_ok") is False, "退出 1 时 browser_ok 应为 false")
    check(doc.get("session_error"), "退出 1 时 session_error 应说明原因")

print(f"  doctor(chromium)：exit={rc} executable={exe}")
PY

# ---------------------------------------------------------------------------
step "4/5 只读 YT_HW_HOME 目录：doctor --json 结构化失败（非 root 时）"
# ---------------------------------------------------------------------------
if [ "$(id -u)" -ne 0 ]; then
  RO_HOME="$TMP/readonly-home"
  mkdir -p "$RO_HOME"
  chmod 555 "$RO_HOME"
  set +e
  YT_HW_HOME="$RO_HOME" YT_HW_HEADLESS=true uv run yt-hw doctor --json \
    >"$TMP/ro.json" 2>"$TMP/ro.err"
  ro_rc=$?
  set -e
  chmod 755 "$RO_HOME"
  uv run python - "$TMP/ro.json" "$ro_rc" "$TMP/ro.err" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
rc = int(sys.argv[2])
err_path = pathlib.Path(sys.argv[3])


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"smoke: 失败：{message}")


text = path.read_text(encoding="utf-8")
if not text.strip():
    raise SystemExit(
        "smoke: 失败：只读目录 doctor --json 未输出 JSON；stderr:\n"
        + err_path.read_text(encoding="utf-8", errors="replace")
    )
try:
    doc = json.loads(text)
except json.JSONDecodeError as exc:
    raise SystemExit(f"smoke: 失败：只读目录 doctor --json 不是合法 JSON：{exc}") from exc

check(rc == 1, f"只读目录 doctor 应退出 1，实际 {rc}")
check(doc.get("state_dir_writable") is False, "只读目录 state_dir_writable 应为 false")
error = doc.get("state_dir_error") or ""
check("状态目录不可写" in error and "YT_HW_HOME" in error, f"state_dir_error 提示不完整：{error!r}")
check(doc.get("database_ok") is False and doc.get("browser_ok") is False, "只读目录不应打开数据库或浏览器")
print("  只读目录：doctor 结构化失败与 YT_HW_HOME 提示符合预期")
PY
else
  echo "  以 root 运行，跳过 chmod 555 只读目录检查（普通文件场景已在 1/5 覆盖）"
fi

# ---------------------------------------------------------------------------
step "5/5 本机夹具：Playwright 自带 Chromium + FreeBrowserDriver/FreeOperations（就绪/画布/文本点击/引用失效）"
# ---------------------------------------------------------------------------
uv run python - "$TMP" <<'PY'
import functools
import http.server
import json
import pathlib
import sys
import threading

from playwright.sync_api import sync_playwright

from yt_hw.adapters.free.driver import FreeBrowserDriver
from yt_hw.adapters.free.journal import FreeJournal
from yt_hw.adapters.free.ops import FreeOperations

root = pathlib.Path(sys.argv[1])


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"smoke: 失败：{message}")


site = root / "fixture-site"
site.mkdir(parents=True, exist_ok=True)
(site / "index.html").write_text(
    """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>冒烟测试页</title></head>
<body>
  <h1>离线夹具正文</h1>
  <p>这段文字只存在于本机 127.0.0.1 的临时目录，不涉及真实课程。</p>
  <button id="go" type="button">点我一下</button>
  <div id="out">尚未点击</div>
  <script>
    document.getElementById('go').addEventListener('click', function () {
      document.getElementById('out').textContent = '已点击';
    });
  </script>
</body>
</html>
""",
    encoding="utf-8",
)
(site / "canvas.html").write_text(
    """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>画布夹具页</title></head>
<body>
  <h1>画布页</h1>
  <canvas id="board" width="240" height="120" style="display:block;background:#eee"></canvas>
</body>
</html>
""",
    encoding="utf-8",
)
(site / "loading.html").write_text(
    """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>加载中夹具页</title></head>
<body>
  <div class="loading" style="display:block">加载中…</div>
  <p>仍在加载的正文</p>
</body>
</html>
""",
    encoding="utf-8",
)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        return


handler = functools.partial(QuietHandler, directory=str(site))
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()

session_dir = root / "home-free" / "free" / "sessions" / "smoke"
session_dir.mkdir(parents=True, exist_ok=True)
url = f"http://127.0.0.1:{server.server_address[1]}/index.html"

try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 900}, locale="zh-CN")
            try:
                context.new_page()
                driver = FreeBrowserDriver(context, session_dir)
                journal = FreeJournal(session_dir, "smoke")
                ops = FreeOperations(driver, journal, session_id="smoke")

                def ref_numbers(snapshot):
                    return sorted(
                        int(str(item["ref"])[1:])
                        for item in (snapshot.get("elements") or [])
                        if isinstance(item, dict)
                        and isinstance(item.get("ref"), str)
                        and str(item["ref"]).startswith("e")
                    )

                opened = ops.dispatch("goto", {"url": url})
                check(opened.get("ok") is True, f"goto 失败：{opened}")
                check(opened.get("url_after") == url, f"goto url_after 异常：{opened.get('url_after')!r}")
                check(opened.get("navigated") is True, "goto 应标记 navigated=true")
                snap = ops.dispatch("snapshot", {})
                check(snap.get("ok") is True, f"snapshot 失败：{snap}")
                check("离线夹具正文" in snap.get("text", ""), "snapshot 正文缺少夹具文字")
                check(snap.get("title") == "冒烟测试页", f"snapshot 标题异常：{snap.get('title')!r}")
                check(str(snap.get("url", "")).startswith("http://127.0.0.1:"), "snapshot URL 异常")
                check(snap.get("ready") is True, f"夹具首页应就绪：{snap.get('ready')!r}")
                check(snap.get("ready_state") == "complete", "ready_state 应为 complete")
                check(snap.get("document_state") == "complete", "document_state 应为 complete")
                check(snap.get("loading") is False, "夹具首页 loading 应为 false")
                check(snap.get("canvas_detected") is False and snap.get("canvas_count") == 0, "首页不应检测到 canvas")
                elements = snap.get("elements") or []
                check(isinstance(elements, list) and bool(elements), "snapshot 未发现可交互元素")
                first_refs = ref_numbers(snap)
                check(bool(first_refs), "snapshot 元素缺少 ref")

                waiting = ops.dispatch("wait", {"ready": True, "timeout_ms": 3000})
                check(waiting.get("ok") is True, f"wait --ready 失败：{waiting}")
                check(waiting.get("condition") == "ready", "wait --ready condition 应为 ready")
                check(waiting.get("ready") is True and waiting.get("ready_state") == "complete", "wait --ready 结果异常")
                check(waiting.get("matched") is True, "wait --ready matched 应为 true")

                grep_snap = ops.dispatch("snapshot", {"grep": "点我"})
                check(grep_snap.get("ok") is True, f"snapshot --grep 失败：{grep_snap}")
                check(grep_snap.get("grep_matches", 0) >= 1, "grep_matches 应至少为 1")
                hits = grep_snap.get("text_hits") or []
                check(
                    any(isinstance(hit, dict) and hit.get("clickable") and hit.get("ref") for hit in hits),
                    f"grep text_hits 应包含可点击目标：{hits!r}",
                )
                check("click --text" in str(grep_snap.get("grep_hint") or ""), "grep_hint 应提示 click --text")
                grep_refs = ref_numbers(grep_snap)
                check(grep_refs and min(grep_refs) > max(first_refs), "新快照引用编号应单调递增、不复用")

                stale_ref = f"e{first_refs[0]}"
                stale = ops.dispatch("click", {"ref": stale_ref})
                check(stale.get("ok") is False, "旧快照引用不应仍可点击")
                stale_msg = str((stale.get("error") or {}).get("message") or "")
                check("不在当前快照中或已失效" in stale_msg, f"旧引用错误未提示重新快照：{stale_msg!r}")

                clicked = ops.dispatch("click", {"text": "点我一下"})
                check(clicked.get("ok") is True, f"click --text 失败：{clicked}")
                check(clicked.get("clicked") is True and clicked.get("text") == "点我一下", "click --text 结果异常")
                check(clicked.get("target_name") == "点我一下", f"target_name 异常：{clicked.get('target_name')!r}")
                check(clicked.get("url_before") == url and clicked.get("url_after") == url, "click 元数据 url_before/url_after 异常")
                check(clicked.get("navigated") is False and clicked.get("page_changed") is False, "文本点击不应标记导航/页面变化")
                check(clicked.get("new_tabs") == [], "文本点击不应发现新标签页")
                check(clicked.get("active_frame_id") == "f0" and clicked.get("frame_count") == 1, "click frame 元数据异常")
                check(clicked.get("active_tab_id") == "t1", f"active_tab_id 异常：{clicked.get('active_tab_id')!r}")

                after_click = ops.dispatch("snapshot", {})
                check(after_click.get("ok") is True, f"点击后 snapshot 失败：{after_click}")
                check("已点击" in after_click.get("text", ""), "click --text 未触发夹具按钮")
                after_refs = ref_numbers(after_click)
                check(after_refs and min(after_refs) > max(grep_refs), "点击后快照引用编号应继续递增")

                loaded_canvas = ops.dispatch("goto", {"url": f"http://127.0.0.1:{server.server_address[1]}/canvas.html"})
                check(loaded_canvas.get("ok") is True, f"goto canvas 失败：{loaded_canvas}")
                check(loaded_canvas.get("page_changed") is True and loaded_canvas.get("refs_hint"), "导航应标记页面变化并提示引用失效")
                canvas_snap = ops.dispatch("snapshot", {})
                check(canvas_snap.get("ready") is True, "画布页应就绪")
                check(canvas_snap.get("canvas_detected") is True, "画布页应检测到 canvas")
                check(int(canvas_snap.get("canvas_count") or 0) >= 1, "canvas_count 应 >= 1")
                check("shot" in str(canvas_snap.get("canvas_hint") or ""), "canvas_hint 应提示使用 shot")

                stale_after_nav = ops.dispatch("click", {"ref": f"e{after_refs[0]}"})
                check(stale_after_nav.get("ok") is False, "导航后的旧引用不应仍可点击")
                nav_msg = str((stale_after_nav.get("error") or {}).get("message") or "")
                check("页面已变化" in nav_msg, f"导航后旧引用错误未提示页面已变化：{nav_msg!r}")

                loaded_loading = ops.dispatch("goto", {"url": f"http://127.0.0.1:{server.server_address[1]}/loading.html"})
                check(loaded_loading.get("ok") is True, f"goto loading 失败：{loaded_loading}")
                loading_snap = ops.dispatch("snapshot", {})
                check(loading_snap.get("ready") is False and loading_snap.get("loading") is True, "加载遮罩页应报告未就绪")
                check("wait --ready" in str(loading_snap.get("ready_hint") or ""), "ready_hint 应提示 wait --ready")
                ready_timeout = ops.dispatch("wait", {"ready": True, "timeout_ms": 300})
                check(ready_timeout.get("ok") is False, "加载遮罩页 wait --ready 应超时")
                timeout_msg = str((ready_timeout.get("error") or {}).get("message") or "")
                check("超时" in timeout_msg and "snapshot" in timeout_msg, f"wait --ready 超时提示异常：{timeout_msg!r}")

                journal_path = session_dir / "journal.jsonl"
                check(journal_path.is_file(), "自由模式 journal.jsonl 未生成")
                records = [json.loads(line) for line in journal_path.read_text(encoding="utf-8").splitlines() if line.strip()]
                ops_seen = {record.get("op") for record in records if isinstance(record, dict)}
                check({"goto", "snapshot", "wait", "click"} <= ops_seen, f"journal 缺少记录：{ops_seen}")
                click_args = [
                    record.get("args") or {}
                    for record in records
                    if isinstance(record, dict) and record.get("op") == "click"
                ]
                check(
                    any("text_sha256" in args and "text" not in args for args in click_args),
                    f"journal 不应回显 click --text 原文：{click_args!r}",
                )
                print(
                    "  夹具检查：ready/wait/click --text/单调引用/grep text_hits/canvas/加载提示/旧引用失效"
                    f"；title={snap.get('title')!r} elements={len(elements)} journal_ops={sorted(ops_seen)}"
                )
            finally:
                context.close()
        finally:
            browser.close()
finally:
    server.shutdown()
    server.server_close()
PY

# ---------------------------------------------------------------------------
if [ "${YT_HW_SMOKE_REAL_FREE:-0}" = "1" ]; then
  step "可选：真实雨课堂首页的 free open / snapshot / close（不登录、不提交；YT_HW_SMOKE_REAL_FREE=1）"
  REAL_HOME="$TMP/home-real-free"
  export YT_HW_HOME="$REAL_HOME"
  export YT_HW_BROWSER_CHANNEL=chromium
  set +e
  uv run yt-hw free open --json >"$TMP/real-open.json" 2>"$TMP/real-open.err"
  real_open_rc=$?
  set -e
  if [ "$real_open_rc" -ne 0 ]; then
    cat "$TMP/real-open.err" >&2 || true
    fail "可选真实 free open 失败（退出码 $real_open_rc）；需要可见桌面/网络；详见上方输出"
  fi
  uv run yt-hw free snapshot --json >"$TMP/real-snapshot.json" 2>"$TMP/real-snapshot.err" || {
    uv run yt-hw free close >/dev/null 2>&1 || true
    fail "可选真实 free snapshot 失败，详见 $TMP/real-snapshot.err（已尝试 close）"
  }
  uv run yt-hw free close --json >/dev/null 2>&1 || true
  uv run python - "$TMP/real-snapshot.json" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
payload = json.loads(path.read_text(encoding="utf-8"))
if payload.get("ok") is not True or not payload.get("title") and not payload.get("text"):
    raise SystemExit("smoke: 失败：真实 free snapshot 返回异常或为空")
print(f"  真实 free open/snapshot/close 成功：title={payload.get('title')!r}")
PY
else
  echo ""
  echo "（跳过真实 free open；设置 YT_HW_SMOKE_REAL_FREE=1 可额外验证真实首页打开，不登录/不提交）"
fi

printf '\nsmoke: 全部通过\n'
