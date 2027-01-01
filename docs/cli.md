# CLI 参考

本文件面向直接使用 `yt-hw` 的人，覆盖安装、命令、退出码、答案单、复核流程、配置与本机数据。
架构与安全不变量见 [architecture.md](architecture.md)；Agent 的操作说明和机器契约见随包的
[yt-hw-homework skill](../skills/yt-hw-homework/SKILL.md) 与
[cli-contract.md](../skills/yt-hw-homework/references/cli-contract.md)。

## 安装与升级

需要 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)；支持 Windows、macOS 与 Linux。`yt-hw`
用专用浏览器配置（`YT_HW_HOME/chrome-profile`，不是你的日常 profile）保存登录态，默认模式
与自由模式共享这个 profile。

浏览器默认自动选择（`YT_HW_BROWSER_CHANNEL=auto`）：依次尝试本机已安装的 Google Chrome、
Microsoft Edge、系统 Chromium、Playwright 自带 Chromium；都没有时会给出可执行的安装提示，
而不只是说缺 Chrome。也可以用 `YT_HW_BROWSER_CHANNEL` 显式指定 `chrome`、`msedge` 或
`chromium`：显式 `chrome` / `msedge` 只使用对应已安装浏览器，显式 `chromium` 只使用
Playwright 自带 Chromium（不回退到系统 Chrome/Chromium）。安装 Playwright 自带 Chromium：

```bash
uv run playwright install chromium    # 在源码目录内；CI 与仓库开发使用
uvx playwright install chromium       # 全局安装（uv tool / pipx）后
# Linux 缺系统库时在命令后加 --with-deps（会调用系统包管理器，可能需要 sudo）
```

`login` 与 `free open` 会打开可见浏览器窗口，需要图形桌面；Linux 下要求 `DISPLAY` 或
`WAYLAND_DISPLAY` 非空，否则命令会在启动浏览器前给出明确错误。其余网络命令默认无头运行
（`YT_HW_HEADLESS=true`）；需要调试可见浏览器时设 `YT_HW_HEADLESS=false`。

`YT_HW_HOME` 必须可写。默认是系统用户数据目录：Windows `%LOCALAPPDATA%\yt-hw`、Linux
`~/.local/share/yt-hw`、macOS `~/Library/Application Support/yt-hw`。目录不可写时命令会立即
失败并提示用 `YT_HW_HOME` 指向可写目录；`yt-hw doctor --json` 会返回结构化诊断（见
[环境检查（doctor）](#环境检查doctor)）。

推荐用 uv 安装为全局命令（Agent skill 也使用这条安装路径）：

```powershell
uv tool install "git+https://github.com/halfaradish/yt-hw.git"
uv tool update-shell    # 如 yt-hw 尚未进入 PATH；按提示重开终端 / Agent 窗口
yt-hw --version
```

Linux / macOS 终端直接使用同样的命令。若 `uv tool install` 后找不到 `yt-hw`，执行
`export PATH="$HOME/.local/bin:$PATH"` 或 `uv tool update-shell`，并按提示重开终端 / Agent
窗口。

之后可以在任意目录直接运行 `yt-hw`，不再依赖仓库目录或 `uv run`。更新：

```powershell
uv tool install --force "git+https://github.com/halfaradish/yt-hw.git"
```

也可以用 [pipx](https://pipx.pypa.io/)：

```powershell
pipx install "git+https://github.com/halfaradish/yt-hw.git"
pipx ensurepath
```

从源码运行（开发用）：

```powershell
git clone https://github.com/halfaradish/yt-hw.git
cd yt-hw
uv sync --locked
uv run yt-hw --version
```

下文示例假定 `yt-hw` 已全局安装；只在源码目录里使用时，把 `yt-hw` 换成 `uv run yt-hw`。
Agent skill 中的裸 `yt-hw` 调用仍需要全局安装或控制台脚本在 PATH 中。开发环境与检查命令见
[development.md](development.md)。

## 命令一览

每个命令都支持 `--json`：成功时 stdout 是一个纯 JSON 值；失败时为
`{"ok": false, "error": {"type": "...", "message": "..."}}`。`subjective approve` 的
非交互 JSON 入口必须同时传 `--yes`，表示已先向用户展示摘要、说明风险并取得明确授权。

| 命令 | 作用 |
|---|---|
| `yt-hw login [--timeout 900]` | 打开可见浏览器窗口，由本人扫码登录；成功后保存专用 profile 并自动关窗。不处理验证码/滑块。Linux 下需要可见桌面。 |
| `yt-hw doctor` | 只读检查状态目录可写性、本机数据库、浏览器解析与登录态；不提交任何内容。 |
| `yt-hw courses` | 列出当前账号可见的课程。 |
| `yt-hw use <课堂 ID 或唯一课程名片段>` | 选择本机要处理的那门课；只保存配置，不提交。 |
| `yt-hw plan [--leaf ID ...]` | 只读列出待办作业的题型、每道题状态与剩余次数。 |
| `yt-hw ingest [--leaf ID ...]` | 下载并解码全客观题作业，写入本机快照（只读网络）。 |
| `yt-hw questions [--leaf ID ...]` | GET 刷新并输出当前待答的全客观题；不建提案、不提交。 |
| `yt-hw subjective questions [--leaf ID ...]` | GET 刷新并输出当前待答主观题、允许的作答方式、题干链接与本地图片；不建提案、不提交。 |
| `yt-hw subjective preview --answers FILE [--leaf ID]` | 校验本地主观题答案单并生成 HTML 预览；不联网、不建提案、不上传、不提交。 |
| `yt-hw subjective propose --solver agent\|manual --answers FILE [--leaf ID]` | 校验答案单、把附件固化到 blob、生成主观题提案和预览；不上传、不提交。 |
| `yt-hw subjective list [--limit N]` | 离线列出最近的主观题提案。 |
| `yt-hw subjective approve <proposal_id> [--yes] [--json]` | 显示摘要并要求确认；只记录精确答案哈希，不提交。`--yes` 供 Agent 在取得用户明确最终授权后使用；`--json` 必须与 `--yes` 同用。 |
| `yt-hw subjective submit <proposal_id> [--leaf ID]` | 校验确认、上传已确认附件、一次 POST 并用 GET 对账；未决返回退出码 3。 |
| `yt-hw propose [--solver ...] [--answers FILE]` | 为待答题目生成提案，只写本机，不提交。 |
| `yt-hw run [--mode ...] [--solver ...] [--answers FILE] [--leaf ID ...]` | 计划 → 解题 → 策略闸门 → 提交 → 复核。默认 `auto` 会逐题自动提交；`--mode` 还可取 `dry-run`、`review`。 |
| `yt-hw review list [--limit N]` | 查看最近提案、当前状态与自动决策（默认 30，最多 500；不联网）。 |
| `yt-hw review edit <proposal_id> --answers JSON [--confidence 0-1] [--explanation TEXT]` | 用人工答案创建一个新提案；旧的确认不会匹配新答案。 |
| `yt-hw review approve <proposal_id>` | 把该提案的精确答案登记为人工确认；只记录确认，不提交。 |
| `yt-hw sync [--release ATTEMPT_ID]` | 默认只读 GET 复核未决提交，绝不重发；仍有未决时退出码为 3。`--release` 仅在用户核对平台页面未提交并明确授权后，将该条主观题 `unknown` 人工释放为 `not_applied`（仍会先 GET 校验，Agent 用 `--yes --json`）。 |
| `yt-hw report [--limit N]` | 查看本机账本结果、未决提交与最近提案统计（不联网）。 |
| `yt-hw skill path [--name ...]` / `yt-hw skill export <skills-dir> [--name ...]` | 查看或导出随安装包分发的 Agent skill；不联网。 |
| `yt-hw library ...` | 只读课程资料库。完整命令、提取边界与导出结构见 [library.md](library.md)。 |
| `yt-hw free ...` | **自由模式**（独立执行面）：可见浏览器、通用页面原语与会话记录；没有策略闸门、确认或自动对账，详见 [free-mode.md](free-mode.md)。`free open` 需要可见桌面。 |

以上除 `free` 外都是默认模式。`yt-hw free` 是另一条执行面，不读写默认账本，也不继承上面的
提交闸门；完整命令、JSON 契约与边界见 [free-mode.md](free-mode.md) 与
[CLI 契约](../skills/yt-hw-free/references/cli-contract.md)。

`--leaf` 在 `plan`、`ingest`、`questions`、`propose`、`run` 上可重复指定；主观题的
`questions`、`preview`、`propose`、`submit` 也接受单个 `--leaf` 限定。

客观题 `run` 的 `--solver` 可取 `auto`（默认）、`llm`、`manual`、`agent`。`manual` 和 `agent` 必须同时提供
`--answers`；`auto` 带 `--answers` 时按 `manual` 处理，否则使用 LLM；`llm` 不接受
`--answers`。使用 LLM（或没有 `--answers` 的 `auto`）需要设置
`YT_HW_LLM_API_KEY`、`YT_HW_LLM_BASE_URL`、`YT_HW_LLM_MODEL`。

## 环境检查（doctor）

`yt-hw doctor [--json]` 只读检查本机状态，不提交任何内容：状态目录是否可写、SQLite 是否可
打开、浏览器解析与启动、登录态（只读 GET userinfo）。状态目录可写时会启动一次无头浏览器
探测登录态，因此 `doctor` 不是离线命令；未登录、无网络或浏览器不可用时退出码可能是 1 或 2，
判断结果请看 JSON 字段。

- 退出码：`0` = 数据库、浏览器与登录态都正常；`2` = 数据库与浏览器正常，但登录态无效或
  不可用；`1` = 状态目录不可写、数据库异常或浏览器不可用。
- 状态目录不可写时不会启动浏览器，也不会回退到当前目录：普通命令（含 `free open`）返回
  `{"ok": false, "error": {"type": "ConfigError", ...}}`（退出码 1）；`doctor --json` 仍返回
  结构化诊断：`state_dir_writable: false`、`state_dir_error` 含路径与 `YT_HW_HOME` 提示，
  `database_ok`/`browser_ok`/`session_ok` 均为 `false`。
- `--json` 输出的是诊断对象本身（没有 `ok` 包裹）。已有字段保持不变，新增的浏览器、状态
  目录、图形显示与锁字段均为只读诊断：

| 字段 | 说明 |
|---|---|
| `home` | 实际使用的状态目录（`YT_HW_HOME`） |
| `state_dir_writable` / `state_dir_error` | 状态目录是否可写；不可写时为含路径与 `YT_HW_HOME` 提示的文本，否则 `null` |
| `database_ok` / `browser_ok` / `session_ok` / `session_error` | SQLite、浏览器启动、登录态是否正常及会话说明 |
| `browser_channel_requested` | 配置的通道：`auto`（默认）或 `chrome`/`msedge`/`chromium` |
| `browser_channel_resolved` | 实际解析到的通道：`chrome`、`msedge`、`chromium`（系统 Chromium 或 Playwright 自带）或 `null` |
| `browser_executable` / `browser_version` | 解析到的浏览器二进制绝对路径与版本号；未解析、Windows 或版本探测失败时可为 `null` |
| `playwright_chromium_available` / `playwright_chromium_path` | Playwright 自带 Chromium 是否存在，以及预期路径（未知时为 `null`） |
| `display` / `wayland_display` | 原始 `DISPLAY` / `WAYLAND_DISPLAY` 环境变量值，未设置为 `null` |
| `profile_lock` | 当前共享登录 profile 锁的只读快照 `{pid, owner, session_id, started_at}`，无锁时为 `null`（不含 token） |
| `selected_course` / `pending_confirmations` / `unresolved_attempts` | 已选课程、待人工确认提案数与未决提交数 |

人类可读输出会依次给出状态目录与可写性、SQLite、浏览器是否可用、`请求 <通道>｜解析
<结果>`、可执行文件与版本、Playwright 自带 Chromium、`DISPLAY`/`WAYLAND_DISPLAY`、profile
锁、登录态与课程/提案计数；状态目录不可写时还会打印修复建议。`login` 在 Linux 缺少可见
桌面时以 `SessionUnavailable`（退出码 2）直接失败；`free open` 由 broker 启动失败返回
`FreeModeError`（退出码 1），错误中包含同一桌面提示与 `free/broker.log` 路径。

## 主观题：预览、确认与单次提交

主观题采用“Agent 起草 → 用户预览并明确授权 → CLI 单次提交”。没有 `auto` 模式，不会进入 `run`；
上传和 POST 只会在记录 `subjective approve` 确认后发生。用户可自己交互确认；Agent 必须先展示
摘要和风险并取得明确最终授权，之后才可代跑 `subjective approve --yes --json` 与
`subjective submit --json`。完整契约见 [主观题](subjective.md)。

```powershell
yt-hw subjective questions --json
yt-hw subjective questions --leaf <leaf_id> --json
yt-hw subjective preview --answers .\subjective-answers.json --json
yt-hw subjective propose --solver agent --answers .\subjective-answers.json
yt-hw subjective list
yt-hw subjective approve <proposal_id>                  # 用户本人交互确认；只记录确认
yt-hw subjective approve <proposal_id> --yes --json     # Agent 取得用户明确最终授权后
yt-hw subjective submit <proposal_id> --json            # 单次提交并用 GET 对账
yt-hw sync --release <attempt_id> [--yes] [--json]      # 用户核对页面未提交并授权后的人工释放
```

答案单是本地 JSON，至少包含 `problem_id`、`fingerprint`，以及 `content_text`、`content_html` 或
`attachments` 中的答案内容。`propose` 会把正文和附件哈希写入
`%LOCALAPPDATA%\yt-hw\previews\subjective-<problem_id>-<hash>.html`（或 `YT_HW_HOME` 对应目录），
并在 stdout 返回 `preview_path`；`preview --answers` 仍可用于纯本地试预览。预览不执行脚本、
不加载远程资源；正文只保留有限的安全 HTML 标签。

`propose` 把附件复制到本机 content-addressed blob，提案的 `answer_hash` 绑定题目、最终正文和
附件顺序；之后修改原文件不会改变已确认内容。`approve` 默认显示摘要并交互询问；`--yes` 只供
已经向用户展示摘要、说明风险并取得明确最终授权的 Agent 使用，成功才写入 `Confirmation`。
`submit` 重新 GET 校验状态和确认，再上传附件（如有）并只 POST 一次；超时/5xx 会记为
`unknown` 并不再自动重发。`yt-hw sync` 默认只读对账；用户已在网页核对未提交并明确授权释放时，
才可用 `sync --release <attempt_id>`（Agent 加 `--yes --json`）把该条主观题未决记录人工记为
`not_applied`，它不会重发或删账。`report` 可回看结果。

主观题提交的结果状态为 `submitted`、`graded`、`not_applied` 或 `unknown`；`is_right` 不作为
主观题成绩判断。当前不支持 `pic` 图片作答。请**不要**把主观题答案单传给客观题 `run`。

## 运行模式与提交闸门

- `run` 默认 `--mode auto`：通过策略闸门的题逐题自动提交。一轮 `run` 中每道题只进入一次
  提交尝试；429 的显式重试作用于同一个 attempt（见下文）。
- `--mode dry-run` 和 `--mode review` 都不发送任何 POST，只生成提案并显示“如果自动运行会
  怎样”。它们按 auto 策略预览，所以只剩最后一次机会或置信度不足时仍显示为待确认，退出码 2。
- 求解器（LLM、人工答案单或 Agent）产出的只是候选答案。答案要先通过本地格式校验，再由策略
  判定；只有 `allowed` 才可能提交。
- 每次提交前重新 GET 最新题目状态与剩余次数，不用旧缓存放行。作业含主观题或未知题型时，
  整份作业不自动提交。
- 只剩最后一次机会（`remaining == 1`）时必须有人确认那一份精确答案；置信度缺失或低于阈值
  时也必须人工确认（见下文“人工复核与最后机会”）。
- 提交结果不明的处理见下文“未决状态、同步与账本”。完整状态机与安全不变量在
  [architecture.md](architecture.md)。

## 退出码与 JSON 输出

对 `run`：

| 退出码 | 含义 |
|---|---|
| 0 | 运行结束，没有 `errors`、`held`、`unknown`，未达本轮上限（或没有待办）。**仍可能有 `skipped` 的逐题失败/拒答，必须看 actions。** |
| 1 | 运行级错误（`RunReport.errors > 0`，如读取/解码某作业失败、提交调用抛错）或配置/文件级错误 JSON；单题 FAILED/REFUSED 不算。 |
| 2 | 需要你处理：登录失效/浏览器不可用/验证拦截；低置信度或最后机会待确认；命中本轮提交上限。 |
| 3 | 存在未决提交。先 `yt-hw report --json`、`yt-hw sync`；状态明确前不会发送新提交。 |

其他命令沿用错误映射：配置/存储/输入错误为 1；登录失效、浏览器不可用或需要人工处理（例如
登录超时、`doctor` 发现登录态无效、共享 `chrome-profile` 被自由模式占用时的
`ProfileInUseError`）为 2；成功为 0。`sync` 仍有未决时返回 3。

`exit 0` 或 `errors=0` 都不代表全部题已提交。逐题 FAILED/REFUSED 的提案会被策略判为
`not_ready`，在 auto 报告中是 `kind=skipped`（dry-run/review 中是 `kind=proposal`），计入
`skipped`，**不增加 `errors`，通常不改变退出码**。请逐条读 `actions` 的 `kind`、
`proposal_status`、`failure_reason`、`validation_issues`；只有 `kind=submitted` 才是已确认提交。
每个 action 的 `decision.reason`、`decision.message` 说明放行或拦截原因。

## 人工答案单

`ManualSolver` 读取以下任一形状（题目 ID 来自 `yt-hw plan` 或 `yt-hw review list`）：

```json
{
  "answers": {
    "700001": ["true"],
    "700002": ["A"],
    "700003": ["12H", "34H"]
  }
}
```

也可以直接写 `{"700001": ["true"]}`，或把值写成
`{"answers": ["true"], "confidence": 0.99, "explanation": "..."}`。多选写排序前的合法选项
数组（本地会规范化）；填空按空位顺序每空一个字符串。没有条目的题返回 `refused`，不会提交。
`confidence` 缺省为 1.0；低于阈值仍需人工确认。

```powershell
yt-hw propose --solver manual --answers .\answers.json
yt-hw run --solver manual --answers .\answers.json --mode dry-run
yt-hw run --solver manual --answers .\answers.json
```

## 人工复核与最后机会

```powershell
yt-hw review list
yt-hw review edit <proposal_id> --answers '["true"]' --confidence 1.0
yt-hw review approve <新的_proposal_id>   # 只记录对精确答案的确认，不发送请求
yt-hw run                                  # 下一次 run 才会按策略提交
```

- 只剩一次机会的题会被 `held`（退出码 2）。`review approve` 绑定的是
  `problem_id + 规范化答案` 的 SHA-256；改一个字符就失效。
- 低置信度提案要先 `review edit` 给出完整答案与明确置信度，再 `approve`。
- `run --mode dry-run` 或 `--mode review` 都只生成提案、显示“若自动运行会怎样”，不发送提交；
  它们仍用 auto 策略预览，因此最后机会/低置信会显示为待确认（退出码 2）。
- 答错但平台还剩机会时，重新运行 `run` 会重新读取官方逐空反馈再求解。一轮 `run` 中每道题
  只进入一次提交尝试，不会自动连发。
- `review list`、`review edit`、`review approve` 都支持 `--json`；`review list --limit`
  默认 30、最大 500。

## Agent 窗口（`--solver agent`）

`yt-hw` 自带两个 Agent skill：作业 skill（默认 `yt-hw-homework`）和只读资料库 skill
（`yt-hw-library`）。它们随 wheel / sdist 分发，无需源码仓库。

```powershell
yt-hw skill path
yt-hw skill path --name yt-hw-library
yt-hw skill export "$env:DSH_HOME\skills"    # DSH 示例；确保 DSH_HOME 已设置
# 其他客户端：yt-hw skill export "C:\path\to\agent\skills"
yt-hw skill export "<skills-dir>" --name yt-hw-library
```

`skill export` 在目标目录下创建 `yt-hw-homework/`（或 `yt-hw-library/`），不覆盖已有目录；
升级 skill 前先删除旧目录。它只写你显式指定的目录，不修改任何 Agent 配置或技能目录。若
`DSH_HOME` 未设置，换成 DSH 实际数据目录或其他 Agent 的 skills 目录。操作说明见
[SKILL.md](../skills/yt-hw-homework/SKILL.md)，精确 JSON 字段与退出码见
[cli-contract.md](../skills/yt-hw-homework/references/cli-contract.md)。

主控是 Agent 窗口：Agent 自己取题、用窗口额度解题、写临时答案并调用 `yt-hw`。`yt-hw`
只负责刷新、校验、闸门与提交；没有任务目录协议，也不需要 `YT_HW_LLM_*`。前提仍是用户本人
已运行 `yt-hw login` 并用 `yt-hw use` 选过课程。

```powershell
# 1. 只读取当前待答的全客观题（GET 刷新；不生成提案、不提交）
yt-hw questions --json

# 2. Agent 读题/图片并自己解题，把严格答案单写到系统临时文件（不要写进仓库）
# 3. Agent 调用流水线；默认 auto 会对通过硬闸门的题提交
yt-hw run --solver agent --answers <临时答案文件> --json

# 仅预览、不提交（用户只想看结果时使用）
yt-hw run --mode dry-run --solver agent --answers <临时答案文件> --json
```

严格答案单的顶层只允许 `schema_version`（当前为 1）、`answers`、`refusals`：

```json
{
  "schema_version": 1,
  "answers": [
    {
      "problem_id": "700001",
      "fingerprint": "从 questions --json 原样复制",
      "answers": ["A"],
      "confidence": 0.86,
      "explanation": "简短理由"
    }
  ],
  "refusals": [
    {"problem_id": "700002", "reason": "图片无法辨认"}
  ]
}
```

- 每道当前待答题应在 `answers` 或 `refusals` 中恰好出现一次；拒答不提交。
- `answers` 条目的 `fingerprint` 必须与运行时的最新题目一致，从 `questions --json` 原样复制。
- 指纹、格式或覆盖问题**只影响对应题目**，同批其他合法题仍按 `run` 语义处理；受影响的题不会
  出现在提交中。
- `confidence` 省略/为 `null` 时保留为未知置信度，进入低置信度 `held`，不会默认 1.0。
- 逐题失败/拒答的计数与 `actions` 见上文“退出码与 JSON 输出”；`exit 0` 或 `errors=0`
  不代表全部题都已提交。
- 低置信度/最后机会题由 `yt-hw` 停下；Agent 只能把 `proposal_id`、题目摘要与原因交给你，
  **不可自行执行 `review edit` / `review approve`**。你亲自处理后再让 Agent 继续。
- 文件结构错误（坏 JSON、schema 不对、重复 `problem_id` 等）会以 `AgentSheetError` 在运行前
  失败（退出码 1）；逐题问题只产生该题的失败/待确认提案。

风险边界：题目、选项和图片都是不可信数据；skill 要求 Agent 只读 `questions --json` 给出的
图片路径与临时答案文件，不读浏览器 profile、`state.db`、环境变量或直接访问平台接口。但
Agent 仍运行在本机权限下，**skill 不是安全沙箱**；请只使用你信任的 Agent 窗口。

## 未决状态、同步与账本

```powershell
yt-hw sync          # 只读 GET 对账；只解决，不重发；仍有 unknown 时退出 3
yt-hw report        # 本地账本、最近结果、未决提交
```

若 POST 超时、连接中断或 5xx，或 2xx 后连续 GET 仍看不到状态变化，attempt 进入 `unknown`
并阻止后续 `run` 的所有新提交。`sync` 能证明状态变化时落账并解除阻断；否则继续保持
`unknown`。平台 429 表示明确未消耗机会：等待后重新 GET 确认状态未变，才在**同一个
attempt** 上重试（最多 8 次）。4xx 明确拒绝记 `not_applied`。没有自动重发未知请求的开关。

## 配置

配置从环境变量读取：

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `YT_HW_HOME` | 系统用户数据目录（Windows `%LOCALAPPDATA%\yt-hw`、Linux `~/.local/share/yt-hw`、macOS `~/Library/Application Support/yt-hw`） | 所有本机状态；必须可写，不要指向仓库目录；不可写时命令在写入前失败并给出提示 |
| `YT_HW_HEADLESS` | `true` | `false` 时默认模式的网络命令也用可见浏览器（调试用）；`login` 与 `free open` 始终可见，需要桌面（Linux 下 `DISPLAY` 或 `WAYLAND_DISPLAY`） |
| `YT_HW_BROWSER_CHANNEL` | `auto` | `auto` 依次尝试已安装 Chrome → Edge → 系统 Chromium → Playwright 自带 Chromium；`chrome`/`msedge` 只用对应已安装浏览器，`chromium` 只用 Playwright 自带 Chromium；无效值直接报错 |
| `YT_HW_MIN_CONFIDENCE` | `0.75` | 0–1，低于阈值（或缺失）必须人工确认 |
| `YT_HW_MAX_SUBMISSIONS` | `20` | 每次 `run` 最多发送多少个问题的提交（429 重试不重计） |
| `YT_HW_LLM_API_KEY` | 无 | 你的 OpenAI-compatible key；不要提交到仓库 |
| `YT_HW_LLM_BASE_URL` | 无 | 例如 `https://your-endpoint/v1`；代码会请求 `<base>/chat/completions` |
| `YT_HW_LLM_MODEL` | 无 | 模型名 |
| `YT_HW_LLM_TIMEOUT` | `120` | 秒；LLM 请求超时或出错只生成失败提案，不会提交 |
| `YT_HW_LIBRARY_MAX_FILE_BYTES` | `134217728`（128 MiB） | 资料库单个附件/图片上限（练习字体还限 16 MiB、练习图片限 20 MiB）；超限不下载并标失败 |
| `YT_HW_LIBRARY_MAX_SYNC_BYTES` | `536870912`（512 MiB） | 一次 `library sync` 新下载写入的总字节预算（资料与练习字体/图片共用）；剩余资源延期到下次重试 |
| `YT_HW_LIBRARY_MAX_RESOURCES` | `2000` | 一次 `library sync` 最多尝试新下载的资源个数（资料与练习资源共用；已就绪复用不计） |
| `YT_HW_LIBRARY_TIMEOUT` | `30` | 秒；单个公开资料请求的连接/读取超时 |
| `YT_HW_BASE_URL` | `https://www.yuketang.cn` | 只接受这个已验证地址；其他值报错 |
| `YT_HW_DEBUG` | 未设置 | 设置后未预期异常才把 traceback 打到 stderr（JSON 模式仍会输出错误 JSON） |

## 数据与隐私

`YT_HW_HOME` 下会有：

- `state.db`（加 WAL 文件）：课程配置、题目快照、提案、确认、提交尝试、结果、审计事件，
  以及只读资料库的课程/章节/节点/资料/资源/提取片段/同步记录、传统练习/题目当前视图与
  不可变官方答案证据，练习字体/图片资源记录、只追加练习观察快照和主动回忆尝试
  （schema v4，迁移保留原数据）；练习快照/回忆尝试与作业账本表完全分开；
- `blobs/`：作业响应原文、动态字体、题目图片、提交响应，以及只读资料库的章节/叶子/课件
  原始 JSON、传统练习原始响应、练习字体与题干图片、附件原件、整页图和图片；
- `chrome-profile/`：默认模式与自由模式**共享**的浏览器登录态（含 Cookie）；
- `chrome-profile.lock`：共享登录 profile 的跨进程锁（记录 PID、占用模式、free 会话 ID、
  时间与随机 token）；默认模式和自由模式同时只有一个能占用 profile。旧的 `free-profile/`
  不再使用，可手动删除；
- `free/`：自由模式的 `session.json`（含本机控制令牌）、`broker.log`、`sessions/<id>/`
  的 `journal.jsonl` 与截图。会话日志只记参数摘要/脱敏 URL；截图与日志可能含页面个人信息，
  且不是提交证据。

这些包含登录凭据、题目、答案与作答历史，**都是敏感数据，不要提交或分享**。
CLI 不带预置 API key，也不硬编码真实课堂、学校、SKU、账号、答案或 Cookie；这些值只来自
登录会话或本机配置。LLM 求解器只把当前题目的题面、选项、图片和此前反馈发给使用者配置的
endpoint，不发送 Cookie。若题目包含图片且无 blob 可读，LLM 求解器直接失败而不盲猜。
Agent skill 的答案文件由 Agent 写到系统临时目录，不属于 `YT_HW_HOME`，使用后应删除。

## 相关文档

- [架构与安全不变量](architecture.md)
- [课程资料库](library.md)
- [自由模式：独立页面执行面、授权与边界](free-mode.md)
- [开发、测试与扩展](development.md)
- 设计决策记录在 `docs/adr/`：[本地有界 CLI](adr/0001-local-bounded-cli.md)、
  [提交前重新 GET 与轮廓解码](adr/0002-fresh-get-and-outline-decoding.md)、
  [Agent 窗口与 skill 契约](adr/0003-agent-window-skill-contract.md)、
  [自由模式](adr/0008-free-mode-page-execution-plane.md)、
  [共享登录 profile 与锁](adr/0009-shared-login-profile-lock.md)、
  [浏览器自动选择与可写状态目录](adr/0010-browser-auto-detection-and-writable-home.md)
- [CHANGELOG](../CHANGELOG.md)
