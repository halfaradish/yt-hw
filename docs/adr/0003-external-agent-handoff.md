# ADR 0003：外部 Agent 通过本地任务包交接（Phase 0）

- 状态：采纳（Phase 0）
- 日期：2026-12-24

## 背景

用户可以拿到免费的编程 agent 额度（例如 opencode、WorkBuddy），但没有可用的
OpenAI-compatible 模型端点或 API key，因此不能配置现有 `LLM` 求解器。希望同一套
本地校验、提案、复核和提交闸门也能被这类 agent 使用，同时不把提交权交给外部程序。

## 决定

1. 新增独立于逐题 `AnswerSolver` 的批级文件协议：`agent next` 从当前课程的待办中
   只导出 `OPEN` 的客观题，在 `YT_HW_HOME/agent-tasks/<task-id>/` 写入 `task.json`、
   `prompt.md`、`answer.template.json` 和图片副本。任务绑定 `leaf_id`、`exercise_id`、
   每题 `fingerprint` 与 `created_at/expires_at`（默认 24 小时），不包含 Cookie、
   `state.db`、模型 key 或原始远程图片 URL。
2. `answer.json` 是严格输入：`schema_version == 1`、`task_id` 匹配、每题在
   `answers`/`refusals` 中恰好出现一次、题号在本任务内、答案格式复用
   `check_answer_format`，拒答原因非空。任何结构或格式错误整个拒绝，任务保持
   `open`，允许修正后重提。
3. 通过校验后，`agent submit` 用当前完整 `Problem` 与 `ProblemSnapshot` 通过
   `materialize_proposal` 生成普通 `AnswerProposal`（`solver.kind=agent`），拒答
   生成 REFUSED；并写 `manual_answers.json` 供原有 `run --solver manual` 流程使用。
   此路径不调用 `YuketangGateway.submit`，也不创建 `Attempt`。
4. `confidence` 缺失保留为 `None`，因此策略层按低置信度 `held`。`ManualSolver`
   只在**显式** `"confidence": null` 时保留未知；手写答案单省略该字段的旧默认仍为
   1.0。这样无需新增求解器即可把外部答案送进同一套确认和提交闸门。
5. 任务只能导入一次。未导入、未过期且题目未变时，重复 `agent next` 复用同一任务；题目内容、
   作业版本、待答题目集变化或超过有效期后，任务变为 `expired`，旧回执被拒绝并提示重新取题。
   任务状态保存在任务目录的 `task.json`，不进入 SQLite 账本；提案、确认和尝试仍进账本。
6. 外部 agent 的调用本身不在 Phase 0 内：不安装/启动 opencode、WorkBuddy 等，也不
   假定任何 provider CLI 参数。支持终端的 agent 可自行运行
   `yt-hw agent next --json`；GUI agent 由用户手工交接任务目录。

## 后果

- 没有 API key 也能把作答工作交给任意能读文件的 agent；提交仍只发生在原有
  `run` 的 `prepared → POST → GET` 路径，并受最后机会确认、未决阻断与次数上限约束。
- 任务目录包含题干、图片和答案，是本机敏感数据；`.gitignore` 增加 `agent-tasks/`，
  用户也应避免把 `YT_HW_HOME` 指向仓库。外部 coding agent 通常有本机文件/终端权限，
  任务目录与提示词不是安全沙箱；只应使用可信 agent，并自行检查其行为。
- 重复 `agent next` 会重新 GET 并覆盖本地题目/快照版本；已导入的任务不会被二次使用。
- provider 专用的无界面 driver、任务自动调度、加密任务目录、自动化清理与真正的进程
  隔离留到后续阶段；Phase 0 聚焦稳定的任务/回执契约和人工可调用的 CLI。
