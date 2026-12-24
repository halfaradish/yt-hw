# yt-hw skill 调用契约（Phase 0）

本文件是 `SKILL.md` 的机器可读细节参考。命令默认输出中文人类文本；**Agent 必须加
`--json` 并解析 JSON**。成功时 stdout 是单个 JSON 值；配置/文件错误时为
`{"ok": false, "error": {"type": "...", "message": "..."}}`。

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
`proposal` / `error`）、`problem_id`、`proposal_id`、`answers`、`confidence`、
`decision`、`message`、`outcome`。

退出码（`run`）：

| 退出码 | 含义 | Agent 动作 |
|---|---|---|
| 0 | 无错误/待确认/未决/上限 | 汇总结果；本轮可能已提交若干题 |
| 1 | 至少一题 error；或错误 JSON（配置/解析/文件等） | 读 JSON 定位；不要假设零提交；修正后只补未完成题 |
| 2 | 有 `held`（低置信度/最后机会）或达到本轮上限；或错误 JSON（登录/会话/人工拦截） | 停下；列出待确认 `proposal_id` 交用户亲自 review；不要重跑绕过 |
| 3 | 有 `unknown`/未决提交 | 不重发；只读 `sync --json` 或交用户核对 |

`run` 在 `auto` 模式下可能先提交一部分题，再因另一题出错或 `held` 返回 1/2；所以
**必须逐 action 汇总，不能只看退出码**。`propose --json` 直接返回 `AnswerProposal`
数组，不提交；它同样使用严格答案单和同样校验，但不会应用最后的 `run` 计划/提交流程。

## 4. Agent 不应调用的命令

- `login` / `use`：登录与选课由用户本人处理；
- `review edit` / `review approve`：人工闸门，必须由用户亲自执行；
- 任何不存在的 `agent next/list/submit`；
- 任何直接访问 SQLite、Chrome profile、Cookie 或平台 HTTP 接口的操作。
