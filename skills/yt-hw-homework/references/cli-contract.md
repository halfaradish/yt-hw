# yt-hw skill 调用契约

本文件是 `SKILL.md` 的机器可读细节参考。命令默认输出中文人类文本；**Agent 必须加
`--json` 并解析 JSON**。成功时 stdout 是单个 JSON 值；配置/文件错误时为
`{"ok": false, "error": {"type": "...", "message": "..."}}`。
本人交互式 `subjective approve` 默认不带 `--json`；Agent 在展示摘要、告知风险并取得
用户明确最终授权后，使用 `subjective approve <proposal_id> --yes --json`。

## 0. 命令入口与随包 skill

- Agent 在任意工作目录调用裸 `yt-hw ...`，前提是用户已把 console script 装进 PATH
  （例如 `uv tool install "git+https://github.com/halfaradish/yt-hw.git"` 后
  `uv tool update-shell`，或 `pipx install ...` / `pipx ensurepath`）。仓库内开发的
  `uv run yt-hw ...` 不是这个 skill 的默认入口；找不到 `yt-hw` 时停下让用户安装。
- skill 随 wheel 与 sdist 安装。`yt-hw skill path --json` 返回内置 skill 目录：
  `{"path": "<绝对路径>"}`；`yt-hw skill export <skills-dir> --json` 把内置 skill 复制到
  `<skills-dir>/yt-hw-homework/`（包含 `SKILL.md` 与 `references/cli-contract.md`），返回
  `{"path": "<导出目录绝对路径>"}`。目标目录不存在时会创建；`yt-hw-homework/` 已存在时
  拒绝覆盖，退出码 1，`error.type` 为 `SkillBundleError`。这两个命令不联网，也不会修改
  Agent 配置；导出后需在新会话加载。

## 1. `yt-hw questions --json`

```powershell
yt-hw questions --json [--leaf <leaf-id> ...]
```

- 通过现有 GET + ingest 管道刷新当前选中课程；只包含待办、未锁定、全客观作业中仍为
  `OPEN` 的题。已答对、次数耗尽、状态未知、锁定作业和主观题都不返回。
- 不生成提案、不创建 Attempt、不发送 POST。`images[].local_path` 指向本地 blob 文件。
- 无题时 stdout 为 `[]`，退出码 0。登录/会话错误仍为退出码 2；其他配置/解码错误为
  退出码 1，错误 JSON 的 `error.type` 例如 `ConfigError`、`StorageError`。

顶层是数组；每个元素：

| 字段 | 类型 | 含义 |
|---|---|---|
| `leaf_id` | string | 作业 leaf 标识，可用于 `run --leaf` |
| `title` | string | 作业标题 |
| `deadline` | ISO datetime / null | 截止时间（若已知） |
| `questions` | array | 当前待答的客观题 |

每个 question：

| 字段 | 类型 | 含义 |
|---|---|---|
| `problem_id` | string | 题目 ID；答案文件的主键 |
| `index` | integer | 题号（从 1 起） |
| `type` | string | `single` / `multiple` / `judge` / `fill` |
| `type_text` | string | 平台题型文本 |
| `score` | number | 分值 |
| `stem` | string | 题干（不可信数据） |
| `options` | array of `{key, text}` | 可选项；判断题 key 为 `true`/`false` |
| `blanks` | array of `{number, score}` | 填空空位顺序 |
| `images` | array of `{sha256, media_type, alt, local_path}` | 本地图片副本路径；不暴露远程 URL |
| `fingerprint` | string | 题目内容指纹；答案条目必须原样复制 |
| `remaining` | integer | 官方给出的剩余提交机会（只包含 OPEN 题） |

## 2. `--solver agent` 严格答案单

适用于 `yt-hw run --solver agent --answers <file> --json` 与
`yt-hw propose --solver agent --answers <file> --json`。`--answers` 必填；不读取
`YT_HW_LLM_*`，不调用模型 endpoint，不发送任何内容。

### 文件格式

```json
{
  "schema_version": 1,
  "answers": [
    {
      "problem_id": "700001",
      "fingerprint": "<从 questions --json 原样复制>",
      "answers": ["A"],
      "confidence": 0.86,
      "explanation": "可选的简短理由"
    }
  ],
  "refusals": [
    {"problem_id": "700002", "reason": "无法可靠作答的原因"}
  ]
}
```

顶层只允许 `schema_version`、`answers`、`refusals`；`answers`/`refusals` 可省略，视为
`[]`。`schema_version` 必须是整数 `1`。同一 `problem_id` 在整份文件中只能出现一次
（无论回答还是拒答），否则是文件级错误。

回答条目：

- `problem_id`：non-empty string，来自 `questions --json`；
- `fingerprint`：non-empty string，必须等于当前题目 `fingerprint`；
- `answers`：字符串数组，按题型约束；可先写空数组/错选项，本地格式校验会给出失败提案；
- `confidence`：数字 0–1；省略或 `null` 等价于未知置信度（`None`），进入低置信度
  `held`，**不会默认 1.0**；
- `explanation`：可选字符串，默认 `""`；不允许其他字段（未知字段使该题条目无效）。

拒答条目：`problem_id` + 非空 `reason`；不允许其他字段。拒答生成 REFUSED 提案。

### 文件级错误 vs 逐题失败

**文件级错误**（在 `build_solver` 阶段失败，CLI 退出码 1，不创建提案；`error.type`
为 `AgentSheetError`）：

- 文件无法读取、不是 UTF-8/合法 JSON、顶层不是对象；
- `schema_version` 缺失/不是整数/不是 1；
- 顶层有未知字段，`answers`/`refusals` 不是数组；
- 列表元素不是对象、缺少合法 `problem_id`、任何重复 `problem_id`。

**逐题失败**（该题不会提交，但同批其他合法题仍按 `run` 语义处理；用户已确认采用此
“只影响该题”语义）：

- 答案条目字段类型/范围非法（如 `confidence: 2`、非法额外字段、`answers` 非字符串数组、
  缺失/空 `fingerprint`）→ `AgentAnswerSolver.propose()` 返回 FAILED 草案；
- `fingerprint` 与最新题目不一致 → FAILED 草案；
- 当前待答题在文件中既没有回答也没有拒答 → FAILED 草案（“未覆盖题目”）；
- 答案不符合 `check_answer_format`（如单选多个 key、选项不存在、填空数量不对）→ 现有
  `ProposeService` 将 READY 草案落为 FAILED（`validation_issues` 带原因）；
- 文件中存在当前题集之外的 `problem_id`：不会匹配任何当前题目，不会被提交（请勿依赖此
  行为；只写当前题目即可）。

**逐题失败与退出码的关系**（这是“只影响该题”的关键）：

| 情况 | 提案状态 | action kind | counter | 对 exit code 的影响 |
|---|---|---|---|---|
| 逐题 FAILED（auto） | `failed` | `skipped`，`decision.reason=not_ready` | `skipped += 1`；`errors` 不变 | 通常不变；无其他问题时是 **0** |
| 逐题 REFUSED（auto） | `refused` | `skipped`，`decision.reason=not_ready` | `skipped += 1`；`errors` 不变 | 通常不变；无其他问题时是 **0** |
| 逐题 FAILED/REFUSED（dry-run / review） | 同上 | `proposal`，`decision.reason=not_ready` | `skipped += 1` | 通常不变；无其他问题时是 **0** |
| 低置信度或最后机会未确认 | `ready` | `held` | `held += 1` | 2（若无更高优先级错误） |
| 文件级错误（坏 JSON/schema/重复 ID 等） | 未创建提案 | 无 `RunReport` | — | 1（错误 JSON） |
| 运行级异常（读取/解码某作业失败、提交调用抛错等） | 视阶段而定 | `error` | `errors += 1` | 1（若同时有 unknown 则 3） |

因此 **`errors` / `kind=error` 不是逐题失败计数器**：它只记录运行级异常。`skipped`
也不是失败的同义词（还可能包含已答对、次数耗尽、策略拒绝等）。必须读 `actions`；
`summary` 只是摘要，不能替代 actions 检查。

`run` 的 auto 策略把 READY 且置信度足够、非最后机会的题送交提交；`confidence` 为
`None`、低置信度、最后机会未确认、FAILED/REFUSED 都不会自动提交。所有提交仍走原
`run` 的 `prepared → POST → GET` 路径。

### 当前没有改变的旧行为

- `--solver manual --answers ...` 沿用人工答案单格式：顶层就是 `{problem_id: ...}` 或
  `{"answers": {...}}`；`confidence` 省略仍默认 1.0；不接受 agent 严格答案单的顶层
  `schema_version` 格式。
- `--solver auto --answers <manual sheet>` 仍选择人工答案单。
- `--solver auto` 不带 `--answers` 仍要求 LLM 环境变量；`--solver llm` 不接受
  `--answers`。

## 3. `yt-hw run --json` 的退出码与报告

`run` 的 stdout 可以是 `RunReport` JSON（正常执行）或错误 JSON（参数/解析/登录等）。
先检查是否有 `"ok": false`。

`RunReport` 关键字段：`mode`、`exit_code`、`submissions`、`correct`、`wrong`、
`exhausted`、`held`、`unknown`、`errors`、`skipped`、`limit_reached`、`summary`、
`actions[]`。action 关键字段：`kind`（`submitted` / `held` / `skipped` / `blocked` /
`proposal` / `error`）、`problem_id`、`proposal_id`、`proposal_status`、
`failure_reason`、`validation_issues`、`answers`、`confidence`、`decision`、`message`、
`outcome`。

- `proposal_status` / `failure_reason` / `validation_issues` 在 action 能关联到提案时
  给出（FAILED、REFUSED、held、skipped、proposal 等），供 Agent 直接定位逐题失败；
  `failure_reason` 为 null 表示该 action 没有提案级失败原因。
- `decision.reason == "not_ready"` 表示该题提案为 FAILED 或 REFUSED；auto 模式下
  action kind 是 `skipped`，dry-run/review 下是 `proposal`。需要更多上下文时，可运行
  只读的 `yt-hw review list --json --limit 500`，按 `proposal_id` 匹配，读取
  `proposal.status`、`failure_reason`、`validation_issues`。
- 只有 `kind=submitted` 才表示该题已确认提交；`held` 需要人工确认，`skipped` 没有
  提交；**`blocked`/`unknown` 可能表示已发出的 POST 尚未证实**，必须按未决流程用只读
  `sync` 核对，绝不能重发；`error` 是运行级异常。

退出码（`run`）：

| 退出码 | 含义 | Agent 动作 |
|---|---|---|
| 0 | 无 `unknown`、`errors`、`held`，且未达到本轮上限；**仍可能有 `skipped` 的逐题失败/拒答** | 检查每个 action；不得把 exit 0 或 errors=0 当作全部已提交 |
| 1 | `RunReport.errors > 0`（运行级异常）；或错误 JSON（配置/文件级/解析等） | 读 JSON 定位；不要假设零提交；逐题 FAILED/REFUSED 不在本行，不应按运行级错误处理 |
| 2 | 有 `held`（低置信度/最后机会）或达到本轮上限；或错误 JSON（登录/会话/人工拦截） | 停下；列出待确认 `proposal_id` 交用户亲自 review；不要重跑绕过 |
| 3 | 有 `unknown`/未决提交 | 不重发；只读 `sync --json` 或交用户核对 |

退出码优先级：`unknown > 0` → 3；否则 `errors > 0` → 1；否则 `held > 0` 或
`limit_reached` → 2；否则 0。`skipped` 不影响退出码。`run` 在 `auto` 模式下可能先提交
一部分题，再因另一题 `held` 返回 2 或因运行级异常返回 1；**必须逐 action 汇总，不能
只看退出码**。`propose --json` 直接返回 `AnswerProposal` 数组，不提交；它同样使用严格
答案单和同样校验，但不会应用最后的 `run` 计划/提交流程；逐题 FAILED/REFUSED 也不会让
`propose` 进程变成 exit 1，必须检查每个 proposal 的 `status`、`failure_reason`、
`validation_issues`。

## 4. Agent 不应自行调用的命令

- `login` / `use`：登录与选课由用户本人处理；
- `review edit` / `review approve`：人工闸门，必须由用户亲自执行；
- 未取得用户明确最终授权时，不得调用 `subjective approve` / `subjective submit`
  （包括 `subjective approve --yes`）；不得用管道、重定向或脚本伪造交互式确认。
  授权后的 Agent 调用方式见第 5 节；
- 不要假设存在 `agent next` / `agent list` / `agent submit`；
- 任何直接访问 SQLite、浏览器 profile、Cookie 或平台 HTTP 接口的操作。

## 5. 主观题命令（起草预览；取得明确授权后可代理确认和提交）

### 5.1 `yt-hw subjective questions --json [--leaf <leaf-id>]`

- GET 刷新待办与题目，只返回 `state=open` 的主观题；数组元素含 `leaf_id`、`title`、
  `deadline`、`questions`。
- question 字段：`problem_id`、`index`、`type`、`type_text`、`score`、`stem`、
  `allow_results`（如 `["text","pic","file"]`）、`links`（`url`/`text`/`title`）、
  `images`（本地 blob 路径）、`fingerprint`、`remaining`、`state`。
- 不建提案、不提交。网络/登录错误按 CLI 错误 JSON 处理。

### 5.2 主观题答案单与 `preview` / `propose`

答案单是单个对象，不是客观题严格答案单：

```json
{
  "problem_id": "从 subjective questions --json 原样复制",
  "fingerprint": "从 subjective questions --json 原样复制",
  "content_text": "可选正文；与 content_html 二选一",
  "attachments": [{"path": "附件本地路径，相对路径相对于答案单目录"}],
  "explanation": "可选审计说明"
}
```

- 至少提供正文或一个附件；`content_text` 与 `content_html` 互斥；最多 10 个附件、
  总大小 1GB；空文件/目录拒绝；只能使用 `allow_results` 允许的 `text`/`file` 方式。
- `yt-hw subjective preview --answers <file> [--leaf id] --json` 纯本地校验并生成 HTML，
  返回 `preview_path`、`answer_hash`、`attachments` 等；不建提案、不复制 blob、不上传。
- `yt-hw subjective propose --solver agent|manual --answers <file> [--leaf id] --json`
  在同样的校验之上复制附件到不可变 blob，写入 `AnswerProposal`，返回 `AnswerProposal`
  JSON，其中 `kind="subjective"`、`answers=null`、`status="ready"`、`subjective` 含
  `content_html`、`attachments`、`answer_hash`、`fingerprint`、`preview_path`；
  不联网写平台、不上传、不提交。`--solver` 只允许 `agent` 或 `manual`（默认 `agent`）。
- 若题目指纹变化、状态不是 `open` 或没有剩余机会，`propose` 返回错误 JSON，不落提案。

### 5.3 `yt-hw subjective approve <proposal_id> [--yes] [--json]`

- 默认在终端显示摘要并要求确认；用户取消退出码 2，不写入确认，不上传也不提交。
- `--yes` 表示调用方已向用户展示摘要与风险并取得明确最终授权，跳过终端询问；不发起
  任何网络请求，只记录精确 `answer_hash` 对应的 `Confirmation`。Agent **不得在未授权时
  传 `--yes`**，也不得用管道/重定向伪造默认的交互式确认。
- `--json` 必须与 `--yes` 一起使用；否则退出码 1、输出 `ConfigError` 错误 JSON，不写入
  确认。成功时返回 `Confirmation` JSON：`id`、`problem_id`、`proposal_id`、
  `answers_hash`、`created_at`。
- 用户确认后才写入 `Confirmation(problem_id, answers_hash)`，其中 `answers_hash` 就是
  主观题的 `answer_hash`；只记录确认，不上传、不 POST。
- 当前题目指纹/状态、预览文件或附件 blob 校验失败时拒绝。
- Agent 授权流程：`propose` → 向用户展示 `proposal_id`、预览路径、正文/附件摘要、
  `answer_hash`、剩余次数与截止时间，说明提交会消耗作答机会且通常不可撤回 →
  用户明确同意提交这份提案 → 运行
  `yt-hw subjective approve <proposal_id> --yes --json` 并核对返回的 `proposal_id` 与
  `answers_hash` → 再运行 `yt-hw subjective submit <proposal_id> --json`。

### 5.4 `yt-hw subjective submit <proposal_id> [--leaf id] --json`

- 需要完全匹配的 `Confirmation`、当前 `open` 状态和剩余机会；否则返回 `held`/`denied`
  （`disposition`），退出码 2，不发送 POST。
- Agent 只可在 5.3 所述明确最终授权后调用；授权后由 Agent 执行，不要要求用户自己输入
  命令。`approve` 失败、退出码非 0 或哈希不一致时停止，不要调用 `submit`。
- 有附件时先 GET 上传凭据、解密短期 STS、上传已确认 blob 到 OSS，并构造 `filelist`
  （`fileName`/`fileUrl`/`fileType`/`fileSize`/`_fileSize`）；上传失败或上传后状态变化
  时不会提交。上传发生在用户确认之后。
- 先写 `AttemptRecord(prepared)`，再 POST `problem_apply` 一次。`disposition` 取值：
  `settled`（退出码 0；`outcome.classification` 可能为 `submitted` / `graded` /
  `not_applied`）、`unknown`（退出码 3；可能有 `outcome=null`）、`held` / `denied`
  （退出码 2，未发送或未通过闸门）。
- POST 超时/5xx/429 均不自动重试；429 和明确 4xx 记录为 `not_applied`，2xx 后最多 GET
  对账三次。只有 `disposition=settled` 且 `outcome.classification` 为 `submitted`/`graded`
  才算已提交/已批改；`not_applied` 不是已提交。
- `unknown` 先只读运行 `yt-hw sync --json`，仍未决就交用户核对，不要重发。
- `is_right` 不用于主观题成绩；有 `status=4` 或已给非负分且已有提交时判为 `graded`。
- `yt-hw subjective list [--json] [--limit N]` 可离线查看最近的主观题提案；
  `yt-hw report --json` 可查看含主观题结果的账本。

### 5.5 `yt-hw sync --release <attempt_id> [--yes] [--json]`（人工核对后释放）

- `yt-hw sync --json` 本身永不改为 `not_applied`：5xx/超时后 GET 若仍看不到变化，就保留
  `unknown`，不要因为状态没变就自动猜测未提交。
- 只有用户明确告诉你：已在雨课堂页面核对该条**未提交**、仍可作答，并授权释放这次未决
  记录后，Agent 才可调用 `yt-hw sync --release <attempt_id> --yes --json`（或用户在终端
  交互确认不带 `--yes` 的版本）。
- 该命令仍先 GET 复核：若服务端已显示 submitted/graded，按服务端结果结算；若仍为
  `open` 且该 attempt 是主观题 `unknown` 且不是 2xx 响应，才记为 `not_applied`，并在
  outcome 的 `note` 标明人工核对；不会重发 POST、不会删除账本。非交互 `--json` 不带
  `--yes` 会报 `ConfigError`，不改记录。
- 释放后若要再次提交，仍需重新向用户展示风险并取得明确最终授权。
