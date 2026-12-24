# yt-hw

雨课堂客观作业的本地、限次感知、可审计答题 CLI。

`yt-hw` 是一个单机命令行程序：每位用户只运行自己的那一份，亲自扫码登录自己的雨课堂账号，
选择自己的课程。它只处理**全客观题作业**（单选、多选、判断、填空），不碰主观题、签到、
讨论或考试。v0.1 默认 `auto`，即逐题自动提交——但拿到作答机会之前有几道**不会绕过的硬闸门**：

- 每次提交前重新 GET 题目、评阅次数与状态，不用旧缓存放行；
- 求助 LLM、人工答案单或外部 agent 得到的只是“提案”，答案先做本地格式校验与策略判定；
- 只剩最后一次机会时暂停，必须由人查看并确认**那一份精确答案**；
- 低置信度、拒答、非法答案、未知状态、含主观题的作业一律不自动提交；
- POST 前先把意图写入 SQLite；超时或 5xx 后记为未知，绝不自动重发，必须只读 `sync` 对账；
- 已提交、已判分、已确认的操作和原始证据都进入本机账本，便于追查。

> 使用前请确认所在课程允许此类辅助工具，并遵守平台规则与学校学术诚信要求。
> 本工具不保证分数，不绕过人机验证，也不代替用户本人登录。

## 安装

需要 Python 3.12+、[uv](https://docs.astral.sh/uv/) 和 Google Chrome。
`yt-hw` 用专用 Chrome 配置（不是你的日常 profile）保存登录态；如果使用 Edge，可设置
`YT_HW_BROWSER_CHANNEL=msedge`。

```powershell
git clone <你的仓库地址> yt-hw
cd yt-hw
uv sync --locked
uv run yt-hw --help
uv run yt-hw doctor
```

## 快速开始

```powershell
# 1. 打开可见 Chrome，由本人扫码登录；成功后自动检测并关闭窗口
uv run yt-hw login

# 2. 查看当前学生的课程，选择本机唯一要处理的一门课
uv run yt-hw courses
uv run yt-hw use 900001

# 3. 只读查看待办作业、题型、作答次数与状态
uv run yt-hw plan

# 4. 配好求解器（LLM、人工答案单，或下面的外部 agent 交接）后先预览，再自动运行
#    A. 自带 OpenAI-compatible 模型
$env:YT_HW_LLM_API_KEY  = "..."
$env:YT_HW_LLM_BASE_URL = "https://your-openai-compatible-endpoint/v1"
$env:YT_HW_LLM_MODEL    = "your-model"
#    B. 或者人工答案单（格式见下）
#    --answers .\answers.json

uv run yt-hw run --mode dry-run       # 只生成提案和策略决定，零 POST
uv run yt-hw run                      # 默认 --mode auto：过闸门的题自动提交
```

`run` 的退出码：

| 退出码 | 含义 |
|---|---|
| 0 | 本轮没有错误，没有仍需人工确认的题（或没有待办） |
| 1 | 本地/配置/解码/求解或单题错误，或本轮有错误项 |
| 2 | 需要你处理：登录失效/浏览器不可用/验证拦截；低置信或最后机会待确认；命中本轮提交上限 |
| 3 | 存在**未决提交**。先 `yt-hw report --json`、`yt-hw sync`，在状态明确前不会发送新提交 |

每个命令都支持 `--json`，成功时 stdout 是一个纯 JSON 值；错误时为
`{"ok": false, "error": {"type": "...", "message": "..."}}`。

### 人工答案单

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

也可以直接 `{"700001": ["true"]}`，或把值写成
`{"answers": ["true"], "confidence": 0.99, "explanation": "..."}`。多选写排序前的合法选项
数组（本地会规范化）；填空按空位顺序一个字符串。没有条目的题返回 `refused`，不会提交。
手写答案单省略 `confidence` 仍默认 1.0；显式写 `null` 代表置信度缺失，会触发低置信度闸门。

```powershell
uv run yt-hw propose --solver manual --answers .\answers.json
uv run yt-hw run --solver manual --answers .\answers.json --mode dry-run
```

### 用外部 Agent 答题（无需 API key）

如果你用的是 opencode、WorkBuddy、DSH 或其他能读写本地文件的 agent，不需要模型端点或
`YT_HW_LLM_*` 配置。`yt-hw` 把当前全客观待答题导出成一个本地任务包，agent 只负责按提示
作答，结果仍要经过所有本地校验和提交闸门。

```powershell
# 1. 只读拉取待办并生成任务包（不提交）；也支持 --leaf 限定作业
uv run yt-hw agent next
#    可选 --expires-hours N 设置有效期（默认 24 小时，1–168）

# 2. 让 agent 阅读任务目录里的 prompt.md / task.json / images，
#    把答案写到同一目录的 answer.json。已支持终端的 agent 也可以直接运行
#    `yt-hw agent next --json` 自己取任务。

# 3. 校验 answer.json 并生成提案（不提交）
uv run yt-hw agent submit <task-id> --file <任务目录>\answer.json --agent-name opencode

# 4. 按提示用标准化答案单走原有 manual 路径：先预览，再提交
uv run yt-hw run --mode dry-run --solver manual --answers <任务目录>\manual_answers.json
uv run yt-hw run --solver manual --answers <任务目录>\manual_answers.json
```

任务目录位于 `YT_HW_HOME\agent-tasks\<task-id>\`，包含：

- `task.json`：题目 ID、题型、题干、选项、空位、图片引用和题目指纹；
- `prompt.md`：给 agent 的说明与严格输出格式；
- `answer.template.json`：答案文件空模板；
- `images/`：本地图片副本（不把原始 URL 写进任务包）。

`answer.json` 顶层只能是 `schema_version`（当前为 1）、`task_id`、`answers`、`refusals`。
每道题必须在 `answers` 或 `refusals` 中**恰好出现一次**；答案会按题型做本地格式校验。
`answers[].confidence` 可省略——省略按低置信度处理，不会自动提交，不会像手写答案单那样
默认 1.0。`refusals` 里的题会生成 refused 提案，不进入提交。

- `yt-hw agent list` 查看本机任务（`open` 待作答、`submitted` 已导入、`expired` 已失效）。
- 每个任务带 `created_at`/`expires_at`（默认 24 小时，可用 `agent next --expires-hours`
  在 1–168 小时内调整）；过期后的 `answer.json` 会被拒绝，需要重新 `agent next`。
- 任务尚未导入且题目未变化时，重复 `agent next` 会复用同一个 `task-id`；题目内容、作业版本
  或待答题目集变化后，旧任务自动失效，旧 `answer.json` 会被拒绝并提示重新 `agent next`。
  已导入或已失效的任务不会被复用，`agent next` 会新建任务。
- 一个任务只能导入一次；重复导入被拒绝。`agent submit` 只写提案，任何情况下都不调用
  POST。之后 `run --solver manual` 才按现有策略提交；最后机会/低置信度仍需 `review` 确认。
  如果低置信度条目的 `confidence` 为 `null`，`manual` 路径也会保持未知置信度并 `held`。
- 任务包和回执包含题目与答案，是本地敏感数据，只留在 `YT_HW_HOME`，不要进仓库。任务包
  不包含 Cookie、`state.db` 或 API key；但 coding agent 通常能读取本机文件，**不是安全
  沙箱**。请只把你信任的 agent 用在任务目录上，并在其后检查它是否改动了无关文件。

### 人工复核与最后机会

```powershell
uv run yt-hw review list
uv run yt-hw review edit <proposal_id> --answers '["true"]' --confidence 1.0
uv run yt-hw review approve <新的_proposal_id>   # 只记录对精确答案的确认，不发送请求
uv run yt-hw run                                  # 下一次 run 才会按策略提交
```

- 只剩一次机会的题会被 `held`（退出码 2）。`review approve` 绑定的是
  `problem_id + 规范化答案` 的 SHA-256，改一个字符就失效。
- 低置信度提案要先 `review edit` 给出完整答案与明确置信度，再 `approve`。
- `run --mode dry-run` 或 `--mode review` 都只生成提案、显示“若自动运行会怎样”，不发送提交。
  它们仍会用 auto 策略预览，因此最后机会/低置信会显示为待确认（退出码 2）。
- 答错但平台还剩机会时，重新运行 `run` 会读取官方逐空反馈重新求解。**一轮 `run` 对每道题
  最多一次 POST**；不自动连发，也不会自动重复相同的错答。

### 未决状态、同步与账本

```powershell
uv run yt-hw sync          # 只读 GET 对账；只解决，不重发；仍有 unknown 时退出 3
uv run yt-hw report        # 本地账本、最近结果、未决提交
```

若 POST 超时、连接中断或 5xx，或 2xx 后连续 GET 仍看不到状态变化，attempt 进入 `unknown`
并阻止后续 `run` 的所有新提交。`sync` 能证明状态变化时落账并解除阻断；否则继续保持
`unknown`。平台 429 表示明确未消耗机会：等待后重新 GET 确认状态未变，才在**同一个
attempt** 上重试（最多 8 次）。4xx 明确拒绝记 `not_applied`。没有自动重发未知请求的开关。

## 它不会做什么

- 不处理主观题、未知题型、签到、讨论、考试，也不会把含主观题的作业“拆一半”交。
- 不做 DOM 自动点击、滑块/验证码识别或绕过；遇到人机验证会退出并交给你在可见窗口处理。
- 不自动安装或调用 opencode、WorkBuddy 等外部 agent；通用能力是本地文件协议（`agent next`
  / `agent submit`），由你或可执行终端的 agent 发起。
- 不管理多账号、多课程并行、云同步、代理池；v0.1 不提供常驻定时器或图形界面。
- 不硬编码任何真实课堂、学校、SKU、账号、答案或 Cookie；也不带任何预置 API key。
- 只允许 `https://www.yuketang.cn`；其他学校私有部署或域名会在发请求前报
  `UnsupportedDeployment`。接口/页面由平台控制，v0.1 只覆盖已经实测的这一部署。

## 配置

配置从环境变量读取：

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `YT_HW_HOME` | 用户数据目录（Windows `%LOCALAPPDATA%\yt-hw`） | 所有本机状态；不要指向仓库目录 |
| `YT_HW_HEADLESS` | `true` | `false` 时网络命令也用可见 Chrome（调试用）；`login` 始终可见 |
| `YT_HW_BROWSER_CHANNEL` | `chrome` | Playwright channel，如 `chrome`、`msedge` |
| `YT_HW_MIN_CONFIDENCE` | `0.75` | 0–1，低于阈值（或缺失）必须人工确认 |
| `YT_HW_MAX_SUBMISSIONS` | `20` | 每次 `run` 最多发送多少个问题的提交（429 重试不重计） |
| `YT_HW_LLM_API_KEY` | 无 | 你的 OpenAI-compatible key；不要提交到仓库 |
| `YT_HW_LLM_BASE_URL` | 无 | 例如 `https://your-endpoint/v1`；代码会请求 `<base>/chat/completions` |
| `YT_HW_LLM_MODEL` | 无 | 模型名 |
| `YT_HW_LLM_TIMEOUT` | `120` | 秒；LLM 请求超时或出错只生成失败提案，不会提交 |
| `YT_HW_BASE_URL` | `https://www.yuketang.cn` | 只接受这个已验证地址；其他值报错 |
| `YT_HW_DEBUG` | 未设置 | 设置后未预期异常才把 traceback 打到 stderr（JSON 模式仍会输出错误 JSON） |

### 数据与隐私

`YT_HW_HOME` 下会有：

- `state.db`（加 WAL 文件）：课程配置、题目快照、提案、确认、提交尝试、结果、审计事件；
- `blobs/`：作业响应原文、动态字体、题目图片、提交响应；
- `chrome-profile/`：专用浏览器登录态（含 Cookie）。
- `agent-tasks/`：外部 agent 任务包、图片、回执与标准化答案单（含题目和答案）。

这些包含登录凭据、题目、答案与作答历史，**都是敏感数据，不要提交或分享**。
LLM 求解器只把当前题目的题面、选项、图片和此前反馈发给使用者配置的 endpoint，不发送
Cookie。若题目包含图片且无 blob 可读，LLM 求解器直接失败而不盲猜。

## 安全模型（简版）

详细状态机、策略顺序与威胁边界在 [docs/architecture.md](docs/architecture.md)。

- 先 GET、再判定、再持久化 `prepared` intent，最后才 POST；POST 由策略闸门唯一放行。
- 答案格式在本地规范化为平台载荷：单选/判断一个值，多选排序后的 key 数组，填空按空位。
- 最后机会确认绑定规范化答案的哈希；确认记录本身不触发提交。
- `unknown` 是阻断状态；重试只发生在 429 且平台明确未消耗次数时。`sync` 只 GET。
- 动态字体用独立的 [Noto Sans SC](https://github.com/google/fonts/tree/main/ofl/notosanssc)
  轮廓哈希索引解码（SIL OFL 1.1）；索引来源、字体哈希与算法见
  [PROVENANCE](src/yt_hw/adapters/font/data/PROVENANCE.md)；未知字符会带着
  `FontDecodeError` 停下。
- SQLite 中快照/提案/结果只追加；`save_outcome` 与 attempt 置终态在同一事务。
- 测试默认完全不联网，使用合成数据；真实账号、真实课程 ID、平台字体和答案表不入库。

## 文档

- [架构与安全不变量](docs/architecture.md)
- [开发、测试与扩展](docs/development.md)
- [ADR：本地有界 CLI](docs/adr/0001-local-bounded-cli.md)
- [ADR：提交前重新 GET 与轮廓解码](docs/adr/0002-fresh-get-and-outline-decoding.md)
- [ADR：外部 Agent 本地任务包交接](docs/adr/0003-external-agent-handoff.md)
- [CHANGELOG](CHANGELOG.md)

## 许可证

项目代码以 [MIT](LICENSE) 发布。字体轮廓索引派生自 Noto Sans SC（SIL Open Font
License 1.1）；OFL 全文在 `src/yt_hw/adapters/font/data/OFL.txt`。
