# 架构（v0.1）

`yt-hw` 是一个**单用户、单机、本地状态**的 Python 命令行程序。它不提供云服务、账号池、
远程面板或多租户后端；所有登录态、题目证据、提案与提交尝试都留在运行者的用户目录里。

## 1. 边界与目标

处理范围：

- 当前登录学生账号下，本人选择的一门课程中，待办列表里的**全客观题作业**
  （单选、多选、判断、填空）。
- 查看题型、分值、作答次数与状态；生成可审计的答案提案；按明确策略提交并复核。
- 同一进程里完成；不依赖常驻守护进程、数据库服务或 Electron。

明确不做：

- 主观题、未知题型、课堂签到、讨论、考试、自动播放视频。
- 多账号、多课程并行、云同步、代理池、验证码/滑块绕过或 DOM 自动点击。
- 对没有验证过的学校私有部署作兼容承诺。当前只允许
  `https://www.yuketang.cn`；其他 host 在发出请求前直接拒绝。
- 不保证分数；模型可能答错，平台可能改版，任何答复错误都由使用者承担。

使用前请确认所在课程允许此类辅助工具，并遵守平台规则与学校学术诚信要求。

## 2. 分层

依赖方向由 `.importlinter` 强制：

```text
interfaces -> bootstrap -> adapters -> application -> domain
```

- `domain`：冻结的值对象、枚举、确定性的答案格式/策略/判分规则。无 I/O、无平台 DTO。
- `application`：用案例与端口（Protocol）。只协调端口，不 import HTTP/数据库/浏览器。
- `adapters`：Yuketang 浏览器网关、字体解码、SQLite、文件 blob、人工/LLM 求解器。
- `bootstrap`：组合根；选择求解器、创建本地数据库并延迟打开浏览器。
- `interfaces`：Typer CLI；只解析输入和渲染输出，不承载业务规则。

领域对象都在 `yt_hw.domain.model`；规则在 `yt_hw.domain.rules`；用案例在
`yt_hw.application.usecases`。

## 3. 数据流

```text
login (headed, human QR)
  -> courses / use                      选择唯一课程，保存 classroom_id/university_id/sku_id
  -> plan (GET only)                    待办 -> 作业元数据 -> 题型/次数/状态
  -> ingest (GET only)                  作业原文 / 字体 / 图片 -> blobs
                                        -> 解码后的 Problem + ProblemSnapshot -> SQLite
  -> propose                            求解器 -> 本地格式校验 -> AnswerProposal
  -> agent next (GET only + local files) 待答客观题 -> agent-tasks/<task-id>/task.json
  -> external agent                     读取题目与图片，写不可信 answer.json（不接触 Cookie）
  -> agent submit                       校验结构/覆盖/格式/指纹 -> 只生成 AnswerProposal
  -> review                             查看、编辑、对精确答案 approve
  -> run
       reconcile unresolved (GET)      有未决 -> 立即退出 3，不发新 POST
       plan -> ingest -> propose
       decide_policy                   硬闸门
       SubmitAttemptService            预写 prepared -> POST -> GET 复核
  -> sync (GET only)                    重新核对未决尝试；从不重新 POST
```

### 3.1 资源与证据

- `blobs` 为内容寻址（SHA-256）的原始字节：作业 HTTP 原文、动态字体、题目图片、
  提交响应体。目录布局 `blobs/<前两位>/<sha256>`，写入为原子替换，读出时校验摘要。
- SQLite 保存：settings、exercise/problems 当前版本、只追加的 snapshots、proposals、
  confirmations、attempts、outcomes 与 events。打开时设置 WAL、foreign keys 与
  `synchronous=FULL`；`PRAGMA user_version` 控制前向迁移，遇到更新版本会拒绝打开。
- `snapshots`、`proposals`、`outcomes` 只追加（触发器保护），`Attempt` 可更新不可变字段
  之外只允许迁移到终态。`save_outcome` 与 attempt 置 `settled` 在同一事务里完成。

## 4. 安全不变量

1. **不自动重发非幂等提交。** 每次 POST 前必须先把 `AttemptRecord(status=prepared)`
   COMMIT 到 SQLite。POST 超时、连接中断或 5xx 都变成 `unknown`，本轮立即停止；之后的
   `run` 在本轮 GET 复核解决该尝试前拒绝任何新 POST。
2. **先 GET 再决定。** `SubmitAttemptService` 在每次发送前重新 `fetch_exercise` 并保存
   新 snapshot；不使用旧缓存中的次数/状态来放行。
3. **求解器无提交权。** LLM/人工求解器只返回 `ProposalDraft`。所有答案都要经过本地
   格式校验并写入 `AnswerProposal`；只有 `PolicyService` 的 `allowed=True` 才能进入 POST。
4. **只处理全客观题。** 作业只要含有主观题或未知题型，`AssignmentPlan.objective` 为
   false，`run` 不 ingest、不求解、不提交；单题的策略层再检查一次。
5. **最后机会人工确认绑定精确答案。** `remaining == 1` 时必须有一条
   `Confirmation(problem_id, answers_hash)`，绑定的是规范化答案的 SHA-256，不是提案 ID。
   改一个空格/选项都会失配；`review approve` 本身不发送任何请求。
6. **低置信度不动手。** `confidence` 缺失或低于阈值时 `requires_confirmation=True`，
   `run` 退出码为 2。
7. **未知即停。** `count/my_count` 缺失、负数、矛盾，或 POST 2xx 后连续 GET 仍看不到
   状态变化，都进入 `unknown`；绝不猜测为 0 次或成功。
8. **有限次数。** 每次 run 最多发送 `YT_HW_MAX_SUBMISSIONS` 道题（默认 20）；
   429 重试不新建 attempt；每个用户问题每轮最多一次提交。
9. **不绕过人机验证。** 检测到安全验证/滑块时返回 `HumanInterventionRequired`，由用户
   在可见浏览器自行完成；登录也只开可见 Chrome 让本人扫码。
10. **单部署。** 非 `https://www.yuketang.cn` 的 base URL 抛
    `UnsupportedDeployment`，不会「试一下」。

### 4.1 策略判定顺序

`decide_policy` 是纯函数，顺序如下：

| 顺序 | 条件 | reason | 结果 |
|---|---|---|---|
| 1 | 非客观题 / UNKNOWN | `unsupported_type` | 拒绝 |
| 2 | 提案不是 READY | `not_ready` | 拒绝 |
| 3 | 有校验问题或答案格式错误 | `invalid_answer` | 拒绝 |
| 4 | snapshot 为 correct | `already_correct` | 拒绝 |
| 5 | 状态未知 | `state_unknown` | 拒绝 |
| 6 | 次数已耗尽 | `no_attempts` | 拒绝 |
| 7 | 剩余次数缺失或 ≤0 | `state_unknown` / `no_attempts` | 拒绝 |
| 8 | 置信度缺失或低于阈值 | `low_confidence` | 保留人工确认 |
| 9 | dry-run / review 模式 | `dry_run` / `review_required` | 拒绝 |
| 10 | 只剩 1 次且无精确确认 | `last_chance_requires_confirm` | 保留人工确认 |
| 11 | 以上都不命中 | `ready` | 允许 |

### 4.2 尝试状态机

```text
prepared --POST 明确回复/429--> responded --GET 证实--> settled (outcome)
    |                                |
    +--未发出（明确失败）--> settled    +--超时/5xx/429 用尽/GET 无法证明--> unknown
                                        |
                                        +-- sync 的只读 GET 证实--> settled
                                        +-- 仍无法证明--> unknown（保持阻断）
```

- `429`：记录 429 与 response hash，等待平台给的 retry-after（1–180 秒），重新 GET；
  如果状态未变，**在同一个 attempt 上**再次 POST（最多 8 次 429 重试）。若等待期间状态
  已经变化，直接判分，不再发。
- `2xx`：最多轮询 3 次 GET（首次立即），把 `my_count` 增长、`is_right`、逐空反馈、
  `my_score` 分别传给规则；没有可判定变化则保留 `unknown`。
- `4xx`（非 429）：明确拒绝，GET 确认次数未变后记为 `not_applied`，不重试。
- `SubmissionNotSent`：本地确认未发出（如缺少 CSRF），记 `not_applied`，无网络重试。
- `SubmissionUncertain`：记录 `http_status/response_hash` 为 `unknown`，紧接着做一次
  GET 复核；若已能判定则落账，否则保持 `unknown` 阻止后续发送。

## 5. 动态字体解码

作业响应里的字体 URL 每次可能不同，密文在 `<span class="xuetangx-com-encrypted-font">`
里。解码不依赖第三方破解资源：

1. 用开源 Noto Sans SC 可变字体 **默认实例（wght=100）** 的 glyph 轮廓，
   对 `fontTools.pens.recordingPen.RecordingPen` 的操作序列求 SHA-1，建立
   「轮廓哈希 -> 真实字符」索引；限定 ASCII 可见字符、CJK 标点、CJK 统一汉字、全角字符。
2. 对作业字体逐 cmap 求同样哈希，得到「密文字符 -> 真实字符」。
3. 只替换加密 span 内的字符；span 外文字不动。未知密文字符或无法解析的字体抛
   `FontDecodeError`，该作业本轮报错，不生成提案。

索引为 `src/yt_hw/adapters/font/data/outline_index.json.gz`（21,355 个签名，来自
Noto Sans SC 2.004-H2），与源字体、算法哈希和 SIL OFL 1.1 许可见同目录
`PROVENANCE.md` / `OFL.txt`。生成脚本：`scripts/build_outline_index.py`。

## 6. 求解器边界

`AnswerSolver` 只有 `info` 与 `propose(SolveRequest) -> ProposalDraft`。`SolveRequest`
包含规范化题目、图片引用（blob SHA）、此前的逐空反馈；`ProposalDraft` 只是建议。

- `ManualSolver`：读取用户给出的 JSON 答案单；缺题返回 REFUSED。
- `OpenAICompatibleSolver`：调用用户自己的 OpenAI-compatible `/chat/completions`；
  API key、base URL、模型均由环境变量给出，不内置 key，不自动重试请求。
  系统提示词（`src/yt_hw/prompts/solve_v1.md`）把题面、选项、反馈和图片声明为不可信
  数据，要求只返回 JSON；解析失败、HTTP 错误、超时都变成 FAILED，不会提交。
- 若题目含图片且没有 blob 存储可读，LLM 求解器失败而不是盲猜。

本地 `check_answer_format` 为最终边界：单选 1 个合法 key；多选去重排序后的合法 key
列表；判断 `true`/`false`；填空按空位数量逐空非空。规范化后的答案才参与哈希、确认与
提交载荷构造。

### 6.1 外部 Agent 交接（无模型端点/API key）

外部 agent（如 opencode、WorkBuddy 或 DSH）通常只提供本机文件或终端能力，没有稳定的
OpenAI-compatible 端点，也没有 yt-hw 可用的 key。因此它不实现为逐题同步的 `AnswerSolver`，
而是一条独立的**批级任务通道**：

```text
agent next  ->  agent-tasks/<task-id>/   ->  agent 写 answer.json  ->  agent submit
(GET + 校验)      task.json/prompt.md/        (任意 free agent)          (只写提案)
                  images/answer.template.json
```

- `AgentHandoffService` 只导出当前 `eligible_assignments` 中
  `OPEN` 的客观题，绑定 `leaf_id + exercise_id + 每题 fingerprint` 与
  `created_at/expires_at`（默认 24 小时，`--expires-hours` 可设 1–168 小时）。任务文件只含题面、
  选项、空位、题号、分值、本地图片路径，不含平台 URL、Cookie、`state.db` 或 key。
- 尚未导入、未过期且题目未变化时，`agent next` 复用同一个 `task-id`；题目内容、作业版本、
  `OPEN` 题目集合变化或超过有效期后，旧任务变为 `expired`，旧回执被拒绝。任务只能导入一次。
- `answer.json` 是不可信输入：严格 JSON/Pydantic 结构，`task_id` 必须匹配，每道题在
  `answers` 或 `refusals` 中恰好出现一次；`answers` 用当前完整的 `Problem` 重新做题型/
  选项/空位校验。未知 ID、重复、遗漏、非法答案、空拒答原因都整体拒绝，不留下半份提案。
- 只有全部校验通过后才经 `materialize_proposal` 落 `AnswerProposal`
  （`solver.kind=agent`、`prompt_version=agent-handoff-v1`、evidence 绑定 task 与答案摘要）；
  `refusals` 生成 REFUSED 提案。这条路径没有任何 POST 调用，也不会创建 Attempt。
- 缺失的 `confidence` 保留为 `None`（不是 1.0），`decide_policy` 因而视为低置信度并
  `held`。`agent submit` 同时写 `manual_answers.json`，其中显式 `null` 会被
  `ManualSolver` 保留为未知置信度；手写答案单中**省略** `confidence` 的旧默认仍是 1.0。
  之后 `run --solver manual --answers <manual_answers.json>` 复用原来的全部分析、确认、
  `prepared → POST → GET` 与未决阻断流程。
- 任务存放在 `YT_HW_HOME/agent-tasks/`，和状态、图像一样属于本地敏感数据，不进仓库。
  任务包不是安全沙箱：有 shell/文件权限的 coding agent 仍可读取本机其他文件；prompt
  明确要求它只读任务目录，产品不承诺隔离其进程权限。

## 7. 持久化与报告

- `AttemptRecord.payload_json` 保存 `{"problem_id", "answers"}` 的规范化答案与
  `payload_hash`，不改写平台响应；响应原文在 blob。
- `Outcome` 记录 attempt、after snapshot、分类、逐空反馈、分数差与可能的揭示答案。
  分类：`correct`、`partial_remaining`、`wrong_remaining`、`exhausted`、`unknown`、
  `not_applied`。
- CLI `sync` 重新 GET 所有非终态 attempt；`report` 只读本地账本；`review list` 展示
  最近提案和自动决策。
- CLI 退出码：0 成功/无待办；1 本地错误或本轮有错误/需要修复；2 需人工（登录、验证、
  低置信/最后机会待确认、命中提交上限）；3 存在未决提交，必须先 `sync` / 人工核对。

## 8. 已知边界

- 平台接口与页面由第三方控制，v0.1 只覆盖已实测的单一部署与全客观题型；接口变化会
  以明确错误或停止响应呈现，不会静默提交。
- 一轮 `run` 对每个未答对问题最多一次 POST；答错但还有机会时，重新运行 `run` 会读取
  官方逐空反馈重新求解（LLM 可据此改正），这是有意提供的重试节奏。
- Phase 0 不自动安装或调用 opencode/WorkBuddy；它只提供任务包/回执协议。agent 的调用
  要么由用户发起，要么由能运行终端命令的 agent 主动执行 `yt-hw agent next --json`。
  provider 特定的 headless driver 与无人值守调度留到后续阶段，且需要先实际验证。
- 不保存或上传浏览器 cookie 到任何第三方；LLM 调用只发送当前题目的题面、选项、图片和
  已有反馈，不发送 cookie。是否允许题目内容离开本机取决于使用者对所选 LLM 服务的判断。
