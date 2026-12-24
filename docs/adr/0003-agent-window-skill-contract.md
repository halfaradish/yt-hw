# ADR 0003：Agent 窗口主控与 skill 调用契约

- 状态：已采纳
- 日期：2026-12-24

## 背景

最初尝试的 Phase 0 让 `yt-hw` 生成任务包并等待外部 agent 写回执；这把控制关系做反了。
实际目标是：

- Agent 窗口（OpenCode / DSH 等）是主控和解题者；
- skill 负责告诉 Agent 如何调用 `yt-hw`；
- `yt-hw` 只维护本地状态、校验答案并执行硬闸门，不感知具体 agent 厂商。

Phase 0 的旧提交已用 revert 撤回。本 ADR 记录重新确定的最小契约。

## 决策

1. **Agent 主控。** Agent 加载 `skills/yt-hw-homework/SKILL.md`，调用 `questions --json`
   取题，用自身窗口额度解题，写临时答案文件，再调用 `run --solver agent --answers ...`。
   不引入任务目录、任务 ID、回执生命周期、数据库表或持久化 agent 状态。
2. **只读题目出口。** 新增 `yt-hw questions --json`，复用现有 GET/ingest 管道；只返回
   待办、全客观、未锁定作业中状态为 `OPEN` 的题。题面给出完整字段、本地图片路径、
   `fingerprint` 与 `remaining`；不生成提案、不写 attempt、不调用 POST。缺图片 blob 时
   失败关闭。
3. **无状态严格答案单。** 新增 `--solver agent`，读取一次性本地 JSON：
   `schema_version`、`answers`、`refusals`。回答条目必须有 `fingerprint` 且等于当前
   题目；`confidence` 省略/`null` 保持 `None`，进入现有低置信度 `held`；拒答生成 REFUSED。
4. **逐题失败只影响该题。** 顶层结构错误（坏 JSON/schema/重复 ID）在运行前拒绝；
   fingerprint、格式、覆盖或条目字段问题仅使该题不可提交，同批其他合法题仍走现有
   `run` 语义。提交前仍通过 `ProposeService`、`decide_policy` 与
   `SubmitAttemptService`，没有第二条 POST 路径。逐题 FAILED/REFUSED 在 auto 中记
   `kind=skipped`（dry-run 记 `proposal`）+ `decision.reason=not_ready`，增加 `skipped`，
   不增加 `errors`、不改变退出码；action 带 `proposal_status`、`failure_reason`、
   `validation_issues`，Agent 必须逐条检查。
5. **提交节奏与人工闸门。** 用户要求完成作业时，Agent 可直接运行默认 auto 的 `run`；
   用户只要预览时使用 `--mode dry-run`。低置信度、最后机会和未决状态仍停下。Agent
   只能汇报 `proposal_id`、题目与原因，不能自行运行 `review edit/approve`。
6. **skill 是说明而非沙箱。** skill 声明题干/图片不可信，限制 Agent 只读题目输出里的
   图片路径和临时答案文件，不读浏览器 profile、`state.db`、环境变量或直接调用平台
   HTTP；但 Agent 仍在本机权限下运行，信任边界取决于用户选择的 Agent。

## 不选什么

- 不恢复 `agent next/list/submit`、任务包目录或 `manual_answers.json` 桥接；
- 不做 provider 专用 headless driver，不自动安装 OpenCode / DSH，也不让 `yt-hw` 主动
  启动 agent；
- 不修改 `ManualSolver` 的既有格式与置信度默认；`--solver agent` 是独立的严格契约；
- 不新增网络请求类型或绕过既有 review/提交策略。

## 后果

- Agent 需要能执行终端命令与写临时文件；不满足的窗口只能走原有手工/LLM 流程。
- 严格答案单增加 `questions --json` 与 `--solver agent` 两个 CLI 接口及 skill 文档，
  但不需要数据库迁移或新存储目录。
- 若模型或 Agent 编造 fingerprint/题号，相关题只会 FAILED，不应影响其他合法题；答案
  内容未变时重跑可以复用现有指纹。
- 题目/图片/答案仍属本地敏感数据；skill 的临时答案文件应由 Agent 使用后删除。
