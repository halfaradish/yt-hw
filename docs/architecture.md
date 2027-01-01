# 架构（v0.1）

`yt-hw` 是一个**单用户、单机、本地状态**的 Python 命令行程序。它不提供云服务、账号池、
远程面板或多租户后端；所有登录态、题目证据、提案与提交尝试都留在运行者的用户目录里。

项目有两个并列的执行面：**默认模式**（上述 CLI 流程，保证见 §4）与**自由模式**（§10，独立页面
执行面，不经过 application 层，也不继承 §4 的不变量）。下表「处理范围」「明确不做」均指默认
模式；自由模式的边界见 §10、[ADR 0008](adr/0008-free-mode-page-execution-plane.md) 与
[ADR 0009](adr/0009-shared-login-profile-lock.md)；浏览器自动选择、可见桌面前置检查与状态
目录可写性见 [ADR 0010](adr/0010-browser-auto-detection-and-writable-home.md)。

## 1. 边界与目标

处理范围：

- 当前登录学生账号下，本人选择的一门课程中，待办列表里的**全客观题作业**
  （单选、多选、判断、填空）和**主观题作业**。
- 客观题：查看题型、分值、作答次数与状态；生成可审计的答案提案；按明确策略提交并复核。
- 主观题：读取题型、允许作答方式、题干链接与本地图片；Agent 起草本地答案单，`propose` 固化
  正文/附件快照并生成安全 HTML 预览；用户预览摘要、了解风险并明确授权后，由用户本人交互
  确认或 Agent 执行 `approve --yes --json` 记录精确答案哈希，CLI 才上传已确认附件并单次
  提交、GET 对账。没有 `auto` 模式；自动提交路径仍只处理全客观题。
- 独立的只读课程资料库（M1/M2/M3 + v0.2 复习闭环）：章节/叶子元数据、附件原件、在线课件
  JSON/整页图/图片、传统练习官方证据与可读题面/字体图片、主动回忆和只追加错题快照；
  传统练习官方证据分类与离线复习、离线文本提取与检索、去 URL/签名的离线导出；没有提交或
  答题能力。
- 同一进程里完成；不依赖常驻守护进程、数据库服务或 Electron。

明确不做：

- 主观题图片 `pic` 作答、主观题自动提交/无人值守提交、未知题型、课堂签到、讨论、考试、自动播放视频。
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
- `adapters`：Yuketang 浏览器网关、浏览器环境解析（`browser_env`：通道/可执行文件/桌面/
  状态目录可写性）、登录 profile 锁、字体解码、SQLite、文件 blob、人工/LLM 求解器。
- `bootstrap`：组合根；选择求解器、创建本地数据库并延迟打开浏览器。
- `interfaces`：Typer CLI；只解析输入和渲染输出，不承载业务规则。

领域对象都在 `yt_hw.domain.model`；规则在 `yt_hw.domain.rules`；用案例在
`yt_hw.application.usecases`。

## 3. 数据流

所有命令在写任何状态前先确认 `YT_HW_HOME` 可写（ADR 0010）；`login`/`free open` 打开可见
窗口前在 Linux 检查 `DISPLAY` 或 `WAYLAND_DISPLAY`；浏览器按 `YT_HW_BROWSER_CHANNEL`
（默认 `auto`）解析，失败时给出可执行的安装/指定提示，不自动下载浏览器。

```text
login (headed, human QR)
  -> courses / use                      选择唯一课程，保存 classroom_id/university_id/sku_id
  -> plan (GET only)                    待办 -> 作业元数据 -> 题型/次数/状态
  -> ingest (GET only)                  作业原文 / 字体 / 图片 -> blobs
                                        -> 解码后的 Problem + ProblemSnapshot -> SQLite
  -> questions (GET only)               待办 -> 当前 OPEN 客观题（题面/本地图片/fingerprint）
  -> subjective questions (GET only)    待办 -> 当前 OPEN 主观题（allow_results/links/fingerprint）
  -> subjective preview (local only)    本地答案单 -> 校验/哈希/净化 -> 自包含 HTML 预览
  -> subjective propose                 校验/固化附件 blob -> 主观题 AnswerProposal + preview
  -> subjective approve                 显示摘要 -> 用户确认/获明确授权后 Agent --yes
                                        -> Confirmation(answer_hash)
  -> subjective submit                  upload STS -> OSS -> filelist -> GET -> POST once -> GET
  -> propose                            求解器 -> 本地格式校验 -> AnswerProposal
  -> review                             查看、编辑、对精确答案 approve
  -> run
       reconcile unresolved (GET)      有未决 -> 立即退出 3，不发新 POST
       plan -> ingest -> propose
       decide_policy                   硬闸门
       SubmitAttemptService            预写 prepared -> POST -> GET 复核
  -> Agent 窗口（skill 主控）          questions -> 自行解题 -> 严格答案单 -> run --solver agent
  -> sync (GET only)                    重新核对未决尝试；从不重新 POST
  -> library sync (GET only)           课程签名/章节树/叶子资料/课件清单/传统练习 -> 原始 blob
                                       -> 公开资源流式下载（无 Cookie、白名单、预算、哈希）
  -> library practice / review           离线列传统练习、分类官方键与个人历史、解码后可读复习
  -> library recall / history            离线主动回忆、评分/调度，以及只追加错题/复习快照
  -> library extract / search / export   离线派生文本、字面检索、导出新目录
  -> free open (可见浏览器, 共享 chrome-profile + 锁) + free tabs/frames/...
                                        显式切换 tab/frame；新页 new_tabs 提示 -> snapshot/shot/click/...
                                        通用页面原语 -> free/sessions/<id>/journal + screenshots
                                        （不读写 state.db，不创建 attempt，无策略/对账）
```

### 3.1 资源与证据

- `blobs` 为内容寻址（SHA-256）的原始字节：作业 HTTP 原文、动态字体、题目图片、
  主观题答案已确认附件、提交响应体。目录布局 `blobs/<前两位>/<sha256>`，写入为原子替换，
  读出时校验摘要；主观题提案只引用 blob 哈希，之后不再读取原路径。
- SQLite 保存：settings、exercise/problems 当前版本、只追加的 snapshots、proposals、
  confirmations、attempts、outcomes 与 events；schema v4 的独立 library_* 表包含
  课程、章节、节点、资料、资源、文本文档、同步记录，以及传统练习当前视图、题目、只追加的
  官方答案证据、练习字体/图片资源、只追加练习观察快照与主动回忆尝试（见 8.4）。打开时设置
  WAL、foreign keys 与
  `synchronous=FULL`；`PRAGMA user_version` 控制前向迁移，遇到更新版本会拒绝打开。
- `snapshots`、`proposals`、`outcomes` 只追加（触发器保护），`Attempt` 可更新不可变字段
  之外只允许迁移到终态。`save_outcome` 与 attempt 置 `settled` 在同一事务里完成。

## 4. 安全不变量

以下 1–12 条只对**默认模式**成立；自由模式不套用，见 §10。

1. **不自动重发非幂等提交。** 每次 POST 前必须先把 `AttemptRecord(status=prepared)`
   COMMIT 到 SQLite。POST 超时、连接中断或 5xx 都变成 `unknown`，本轮立即停止；之后的
   `run` 在本轮 GET 复核解决该尝试前拒绝任何新 POST。
2. **先 GET 再决定。** `SubmitAttemptService` 在每次发送前重新 `fetch_exercise` 并保存
   新 snapshot；不使用旧缓存中的次数/状态来放行。
3. **求解器无提交权。** LLM/人工求解器只返回 `ProposalDraft`。所有答案都要经过本地
   格式校验并写入 `AnswerProposal`；只有 `PolicyService` 的 `allowed=True` 才能进入 POST。
4. **自动提交只处理全客观题。** 作业只要含有主观题或未知题型，`AssignmentPlan.objective` 为
   false，`run` 不 ingest、不求解、不提交；单题的策略层再检查一次。主观题使用独立路径：
   `propose` 只写本机；`approve` 记录用户对精确 `answer_hash` 的确认（用户本人交互，或
   Agent 在展示摘要、告知风险并取得明确最终授权后用 `--yes --json` 代跑）；`submit` 先确认
   再上传附件，预写 `AttemptRecord(prepared)` 后只 POST 一次，超时/5xx 进入 `unknown` 并由
   `sync` 只读对账（或仅在用户核对平台页面未提交并明确授权后用 `sync --release` 人工释放
   为 `not_applied`）。没有自动重试或后台任务。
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
   在可见浏览器自行完成；登录也只开可见浏览器窗口让本人扫码。
10. **单部署。** 非 `https://www.yuketang.cn` 的 base URL 抛
    `UnsupportedDeployment`，不会「试一下」。
11. **外部 Agent 不是旁路。** `questions --json` 只读导出当前 OPEN 客观题；
    `--solver agent` 仍只返回 `ProposalDraft`，每条答案以 `fingerprint` 绑定最新题目，
    逐题失败只影响该题，缺失置信度仍为 `None` 并触发低置信度闸门。没有独立于
   客观题独立于 `ProposalService` / `RunService` 的提交路径；主观题走第 12 条的受控路径。
   `skills/` 只是使用说明，不是安全沙箱。
12. **主观题先审后发。** `subjective propose` 不联网写平台；`subjective approve` 只记录
    题目、正文 HTML 与附件 SHA-256 列表组成的 `answer_hash`；`subjective submit` 只接受
    与当前题目指纹、当前状态、精确确认都匹配的 READY 提案。附件在确认后上传，上传本身可
    重试，但 `problem_apply` 只发一次；未决期间拒绝新的提交。`--yes` 只是给已获得明确
    用户最终授权的调用方（含 Agent）记录确认的非交互入口，不是自动提交开关；`is_right`
    不作为主观题成绩。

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
                                         +-- 用户核对页面未提交并授权 sync --release
                                             --> settled（not_applied，note=人工核对）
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
- `sync --release <attempt_id>` 不是自动对账：只有用户明确确认已在平台页面看到未提交并
  授权释放，且该条是主观题 `unknown`、非 2xx 响应、重新 GET 仍为 OPEN 时才记为
  `not_applied`（`outcome.note` 标明人工核对），不重发、不删账；若 GET 已显示提交/批改，
  按服务端证据结算。释放后再次提交仍需重新取得用户明确授权。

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
- `AgentAnswerSolver`（`--solver agent`）：读取主控 Agent 写的严格本地答案单，不调用
  模型 endpoint，不要求 `YT_HW_LLM_*`；顶层 `schema_version/answers/refusals` 的结构
  错误以 `AgentSheetError` 退出 1。每条回答带 `fingerprint`，与当前 `Problem` 不一致时
  该题返回 FAILED；字段非法或未覆盖的题也只产生该题的 FAILED；`confidence` 省略或
  `null` 保持 `None`；拒答生成 REFUSED。答案格式仍由 `check_answer_format` 兜底。
- `OpenAICompatibleSolver`：调用用户自己的 OpenAI-compatible `/chat/completions`；
  API key、base URL、模型均由环境变量给出，不内置 key，不自动重试请求。
  系统提示词（`src/yt_hw/prompts/solve_v1.md`）把题面、选项、反馈和图片声明为不可信
  数据，要求只返回 JSON；解析失败、HTTP 错误、超时都变成 FAILED，不会提交。
- 若题目含图片且没有 blob 存储可读，LLM 求解器失败而不是盲猜。

本地 `check_answer_format` 为最终边界：单选 1 个合法 key；多选去重排序后的合法 key
列表；判断 `true`/`false`；填空按空位数量逐空非空。规范化后的答案才参与哈希、确认与
提交载荷构造。

### 6.1 Agent 窗口主控与 skill 调用契约

主控关系是：**Agent 窗口（OpenCode / DSH 等）读取 skill、取题、用自身窗口解题并调用
`yt-hw`**；`yt-hw` 不做 agent 调度，不创建任务目录，不保存任务/回执状态，也不感知
具体厂商。Phase 0 不再提供 `agent next/list/submit` 或任务卡片协议。

- `QuestionsService`（`yt-hw questions --json`）复用 `IngestService.ingest_pending` 的
  GET 管道，读取最新 bundle，只保留 `ProblemStateStatus.OPEN` 的客观题，返回
  `QuestionAssignment` DTO：`leaf_id/title/deadline/questions`，每题带 `stem/options/
  blanks/images/fingerprint/remaining`。图片只暴露本地 blob 的绝对 `local_path`，不回传
  远程 URL；blob 缺失时以 `StorageError` 失败关闭。它不生成提案、不写 attempt、不 POST。
- `--solver agent`（`AgentAnswerSolver`）是新的严格答案单适配器；答案单写到系统临时
  目录，不进入 `YT_HW_HOME` 或数据库。文件级错误（坏 JSON、schema 版本、顶层字段、
  重复 `problem_id`）在构造阶段拒绝；逐题错误（fingerprint 过期、格式错误、答案缺失、
  拒答原因空）只影响该题，同批其他合法题仍按现有 `run` 语义处理。用户已确认采用此
  “只影响该题”语义。
- 复用现有 `run` / `propose`：`--solver agent --answers <file>` 进入同一个
  `ProposeService`、`decide_policy`、`SubmitAttemptService` 和 review 流程；没有新的
   POST 路径。Agent 在用户要求“完成/提交”时可以直接 `run`（默认 auto）；低置信度、
   最后机会、未决和错误仍按表格退出码停下。人工确认只能由用户亲自运行
  `review edit` / `review approve`；主观题则由 Agent 在展示摘要、告知风险并取得用户明确
  最终授权后运行 `subjective approve --yes --json` 与 `subjective submit --json`。
- skill 位于 `skills/yt-hw-homework/SKILL.md`，精确 JSON 与退出码契约在同目录
  `references/cli-contract.md`。skill 声明题干/图片为不可信数据，要求 Agent 不读取
  profile、`state.db`、环境变量或直接访问平台接口；但 Agent 在本机权限下运行，
  skill 本身不是安全沙箱。
- skill 随发行物分发：sdist 包含 `skills/`，wheel 通过 Hatch `force-include` 把同一
  份文件打进 `yt_hw/skills/yt-hw-homework/`。adapter `skill_bundle` 优先读安装包内
  副本（源码/可编辑安装回退仓库 `skills/`）。CLI 的 `skill path` 返回该目录，
  `skill export <skills-dir>` 只复制到 `<skills-dir>/yt-hw-homework/`、拒绝覆盖已有
  目录、不联网也不修改 Agent 配置。这样 wheel/pip/uv tool 安装的用户与源码用户都能
  取得完全相同的 skill，而不要求 Agent 依赖仓库内 `uv run`。

## 7. 持久化与报告

- `AttemptRecord.payload_json` 保存 `{"problem_id", "answers"}` 的规范化答案与
  `payload_hash`，不改写平台响应；响应原文在 blob。
- `Outcome` 记录 attempt、after snapshot、分类、逐空反馈、分数差与可能的揭示答案。
  分类：`correct`、`partial_remaining`、`wrong_remaining`、`exhausted`、`unknown`、
  `not_applied`。
- CLI `sync` 重新 GET 所有非终态 attempt；`report` 只读本地账本；`review list` 展示
  最近提案和自动决策。
- CLI 退出码：0 运行结束且无 `unknown`、`errors`、`held`、本轮上限（仍可能有逐题
  `skipped` 的 FAILED/REFUSED）；1 运行级 `errors > 0` 或配置/文件级错误 JSON；
  2 需人工（登录、验证、低置信/最后机会待确认、命中提交上限）；3 存在未决提交，必须
  先 `sync` / 人工核对。
- 逐题 FAILED/REFUSED **不是** `errors`：它们是 `not_ready` 提案，在 auto 的
  `RunAction` 中是 `kind=skipped`（dry-run 是 `proposal`），不改变退出码。action 带
  `proposal_status`、`failure_reason`、`validation_issues`，供 Agent 定位逐题原因；
  `summary` 中的“未提交/跳过”数量只是摘要，不能替代逐 action 检查。

## 8. 只读课程资料库（M1/M2/M3 + v0.2 复习闭环）

### 8.1 边界与数据流

- `LibraryService` 只依赖 `application.ports.library` 的 `LibraryGateway`、`LibraryStore`、
  `ResourceFetcher`、`ContentExtractor`、`Clock`。`YuketangLibraryGateway` 只发 GET 读取
  课程/动态签名/章节/叶子资料/封面元数据/detlist/传统练习，不导入或调用作业提交网关。
- `LazyLibraryGateway` 只在第一次网络方法时创建浏览器网关：`library list`、`practice`、
  `review`、`recall`、`history`、`extract`、`search`、`export` 不启动 Chrome、不联网；
  只有 `sync`（及课程解析）
  访问登录会话。
- `sync` 先取课程详情中的当前 `course_sign` 再请求章节；按 `course_chapter/order` 保持章节与
  兄弟顺序递归保存分组、叶子与原始节点 JSON，不丢弃未知 `leaf_type`。重同步把旧行标
  `is_current=0`，按稳定 ID upsert 当前行；历史行不立即删除。每章即使为空也保留。
- 只对当前叶子请求 `leaf_info`，原文进 blob 且哈希写入节点。附件型 / 在线课件型生成
  `library_materials` 与资源计划；传统练习叶子另外只用 GET 读取练习列表，原文进 blob，
  离线分类后写独立的 `library_exercises` / `library_exercise_problems` /
  `library_answer_evidence`、`library_exercise_assets` 和只追加快照，不进入资料材料表或
  作业表。旧考试、课堂活动、未知类型只保留目录元数据。单叶/单资源/单练习失败记录错误码并
  继续其它资源；登录/会话失败终止。

### 8.2 原件、资源与 URL 边界

- 中间表与 JSON 输出不保存资源 URL：领域模型的源 URL 字段 `exclude=True`；持久化和清单
  只保存源主机分类、URL 的 SHA-256 指纹、状态、内容 blob 哈希/大小/媒体类型。原始响应
  （含临时媒体 `auth_key`、`playurl`）仅作为本机内容寻址原件保存在 `blobs/`。
- 公开资源下载器每次 `sync` 复用一个**无 Cookie** 的 HTTP 客户端。仅接受 HTTPS 且无
  userinfo；主机按 `attachment_file/page_cover/image/media/exercise_font/exercise_image`
  角色白名单；每一跳重定向重新校验主机，最多 5 次；不把任意 URL 变成开放代理。响应流按块
  计数，`Content-Length`
  与实际长度须一致；分块经 `FileBlobStore.put_stream` 写入同目录临时文件，计算哈希并
  fsync 后原子发布。异常清理临时文件，不留下半成品 blob/资产状态。
- 每次同步有单文件（图片/练习字体还受更小上限）、总字节和尝试次数预算；资料与练习字体/
  图片共享同一预算。某资源超限或被延期时
  记录 `deferred` + 错误码；下次同步可继续，已 `ready` 且来源指纹一致的资源直接复用，
  不重复下载/计数。内嵌媒体只登记状态 `deferred`/`media_deferred_m4`，不请求 CDN。
- 练习 `data.font` URL 与题面/选项中的 `<img src>` 只在内存形成不可序列化的资源计划，
  解析时即校验角色白名单；资源表仅保存源主机、指纹、状态与 blob 元数据。字体下载后由
  `OutlineFontDecoder` 映射 span 中的密文字符，归档资源仍保留原 TTF blob，解码失败不伪造
  密文。图片按题目出现顺序存 `{ordinal,label,asset_id}`，同一 URL 只归档一次。
- 附件/在线课件的原始响应哈希是 `raw_sha`；另有去除临时签名 URL 后的规范化内容
  `content_sha`。仅带签名的媒体地址轮换导致原始字节变化时，复用已就绪资源与已有文本。
  新资源下载成功或规范化内容改变时，旧派生文本与搜索命中立即失效，必须离线重新提取。

### 8.3 文本派生、检索与导出

- `library_documents` 按资料/资源/页序保存规范化文本片段及定位（附件 `slide:N`、
  在线课件 `page:N`）、页码、提取器版本与文本 SHA-256。提取版本为 `library-docs-v1`。
  `.pptx` 解析 OOXML 关系顺序与 DrawingML `a:t`（合并 run、按段换行），设有 ZIP 条目、
  单部件与总 XML 大小上限并拒绝路径逃逸；旧 `.ppt` 用有界 CFB/FAT/迷你流解析旧文本
  原子记录，属尽力而为、不保真版式；在线课件递归嵌套形状的段落并合并文本 run；其它
  格式/损坏原件记录 `unsupported`/`failed`，不伪装成功。
- `library_extract` 成功后再进 `library_search` 做离线字面子串匹配（ASCII 不区分大小写），
  给出资料/定位/页码/片段/文本哈希。`library_export` 自动完成必要提取，只写入一个不存在
  的目标目录：先写同父目录临时目录，完成后原子改名；拒绝已有目录/symlink、失败清理。
- 导出清单只含规范化状态/哈希/相对路径，不含签名 URL 或原始课件 JSON 中的临时媒体地址；
  附件原件与整页图/图片按安全文件名复制，文本以 `text.md`/`slides.json` 和本地相对链接
  组织。存在传统练习时另写 `practice/review.json` 与 `practice/review.md`，`manifest.practice`
  记录路径和计数。导出内容是课程方的不可信数据，不是可执行脚本；skill 明确要求只当资料
  阅读/引用。

### 8.4 传统练习官方证据、复习查询与隔离

- `classify_official_key` 是纯领域规则，接口不接收个人 `my_answer(s)`。仅 Judgement/
  SingleChoice 的 `user.answer` 或 FillBlank 的完整 `user.answers` 可在明确状态形成
  `available_correct` / `available_revealed_exhausted`；错误且尚有次数、隐藏、未作答、
  载荷异常、主观或未验证题型都有独立状态且 `official_key=null`。`count=-1` 是“无有限
  次数上限”标记，规范为 `max_attempts=null`，不构造有限耗尽证据。
- `LibraryExerciseProblem` 将 `official_key` / `official_evidence_id` 与
  `attempt_history` 分字段；历史只规范化 `my_answer` / `my_answers` 的已知选择/填空/
  主观文本与反馈，不复制未知个人结构。SQLite 的当前题视图可随同步替换，官方证据表只
  追加并由触发器拒绝 UPDATE/DELETE；证据 ID 绑定练习、题目、状态、键载荷与提取器版本。
- `OfflineLibraryExtractor.parse_exercise` 离线规范化 JSON 与有界 HTML：显式传入归档的
  字体字节时解码 `xuetangx-com-encrypted-font` span，题面与选项都输出可读文本；缺字体、
  字体无可用映射、未知非 ASCII 密文字符或 HTML 异常时保留 `[动态字体]`/`[图片]` 安全占位，
  标 `text_decoded=false` 或添加 `exercise_font_decode_failed`。解析器不自行联网，URL 不进
  模型/JSON/存储；原响应只保留本机 blob。`LIBRARY_EXERCISE_VERSION` 为
  `library-exercises-v2`，官方证据 ID 与 extraction 版本绑定，故旧证据不重写、新观察可追加。
- `LibraryService.practice` / `review` 纯离线查询当前节点范围内的练习；`review` 可按
  练习 ID/节点 ID/练习键、题型、仅可复习官方键与关键词过滤。关键词只匹配标题、预览、
  选项、题型与官方答案文本，不匹配个人历史。返回的 `official_key` 与 `attempt_history`
  明确分开；不调用网关、求解器、策略或提交路径。
- 每次成功分类后同步计算规范化快照（题目状态、题面/选项/图片引用、官方证据与个人历史），
  以语义哈希作为 ID `INSERT OR IGNORE`；重复观察不增行，状态或历史变化追加新行，旧快照
  永不更新。快照与回忆尝试分别有 UPDATE/DELETE 触发器拒绝。
- `recall` 只用当前题与官方键：默认队列仅到期、有键题，绝不带 `official_key` 或历史；
  `--answer` 才调用纯领域评分并追加 `library_recall_attempts` / `library-recall-v1`，
  `--reveal` 显式返回官方键且不记录尝试。到期由尝试序列推导：新题即到期、答错 10 分钟后
  重试、连续答对按 1/3/7/14/30/60/90 天间隔；不维护可变计时器。该流程无网关、求解器或
  作业表写入，与作业提交/台账完全隔离。导出只复制已就绪练习图片到 `practice/media/`，
  JSON/Markdown 仅用相对本地路径，不导出字体/快照/回忆尝试或 URL。

## 9. 已知边界

- 平台接口与页面由第三方控制，v0.1 只覆盖已实测的单一部署与全客观题型；接口变化会
  以明确错误或停止响应呈现，不会静默提交。
- 一轮 `run` 对每个未答对问题最多一次 POST；答错但还有机会时，重新运行 `run` 会读取
  官方逐空反馈重新求解（LLM 可据此改正），这是有意提供的重试节奏。
- 不保存或上传浏览器 cookie 到任何第三方；LLM 调用只发送当前题目的题面、选项、图片和
  已有反馈，不发送 cookie。是否允许题目内容离开本机取决于使用者对所选 LLM 服务的判断。

## 10. 自由模式（独立页面执行面）

自由模式让加载了 `yt-hw-free` skill 的 Agent 直接操作页面，用来处理默认模式没有建模的
实时页面任务。设计决策与边界见 [ADR 0008](adr/0008-free-mode-page-execution-plane.md)，
登录 profile 共享与锁的修订见 [ADR 0009](adr/0009-shared-login-profile-lock.md)，浏览器
自动选择、可见桌面前置检查与状态目录可写性见
[ADR 0010](adr/0010-browser-auto-detection-and-writable-home.md)，使用说明见
[自由模式](free-mode.md)。它**不是**默认模式的放宽权限版本，也不继承 §4 的任何不变量。

- **入口与代码边界**：新命令组 `yt-hw free open|close|status|tabs|tab|frames|frame|snapshot|
  shot|click|fill|type|press|scroll|wait|goto|eval`。实现位于 `yt_hw.adapters.free`（state、
  journal、driver、ops、server、broker、client）与 `yt_hw.interfaces.cli.free`；共享 CLI 的
  JSON/错误输出辅助在 `yt_hw.interfaces.cli.support`。`.importlinter` 的 forbidden contract
  禁止自由模式模块 import `yt_hw.application` 与 `yt_hw.domain.rules.policy`。默认命令没有
  自由模式开关；二者共享登录 profile，但不能同时运行（见下）。
- **共享登录 profile 与跨进程锁**：`BrowserSession` 使用默认
  `YT_HW_HOME/chrome-profile`（`free-profile` 已不再使用）。默认与自由模式的每个
  `BrowserSession` 在启动 Playwright 之前必须取得 `YT_HW_HOME/chrome-profile.lock`，持有
  到 Chrome context 与 Playwright 全部关闭之后；锁记录 PID、owner（default/free）、
  free 会话 ID、时间与随机 token，释放时只删自己的锁。锁被活进程持有时抛
  `ProfileInUseError`（`SessionUnavailable` 子类，默认命令退出码 2），消息指出该关哪个
  窗口或运行 `yt-hw free close`；`free open` 在拉起 broker 前预检并直接返回
  `FreeModeError`，broker 内的 `BrowserSession.start()` 再验一次。死 PID 的陈旧锁按进程
  存活自动回收；短暂不完整的锁有 1 秒写入宽限期。共享 `chrome-profile` 让两个模式复用
  登录态，也意味着退登、过期、安全验证、切账号与页面存储改动会互相影响；skill 明确要求
  不得在自由窗口退登或切账号（除非用户明确要求）。
- **会话**：`free open` 生成会话 ID 并拉起独立的本机 broker（`python -m
  yt_hw.adapters.free.broker`，随会话退出；不是常驻守护进程）。broker 在唯一线程里持有
  Playwright 可见浏览器（共享 `YT_HW_HOME/chrome-profile`，打开
  `{base_url}/v2/web/index`）和单线程 loopback HTTP 控制服务：`127.0.0.1` 随机端口、每会话
  随机令牌（保存在权限受限的 `free/session.json`，不打印到 stdout）、拒绝带 `Origin` 的
  请求。`free open` 轮询状态指针直到 broker 就绪（不比较 PID：Windows venv launcher 的
  PID 可与 broker 不同）；已有会话则幂等复用。`free status` 通过进程存活 + 短超时状态查询
  区分「关闭 / 存活但忙」。`free close` 发送 close RPC，等待指针清理。用户直接关闭浏览器
  窗口时 server 循环探测不到存活页面并退出清理。`free open` 的启动失败/超时信息包含
  `free/broker.log` 尾部。
- **浏览器解析与可见桌面**：`BrowserSession.start()` 通过 `adapters/browser_env.py` 解析
  `YT_HW_BROWSER_CHANNEL`：`auto` 依次尝试已安装 Chrome、Edge、系统 Chromium 与 Playwright
  自带 Chromium；`chrome`/`msedge` 只使用对应已安装浏览器；`chromium` 只使用 Playwright
  自带 Chromium。解析结果与检查路径写入 `doctor` 报告。Linux 下可见启动（`login`、`free
  open`、`YT_HW_HEADLESS=false`）在启动前要求 `DISPLAY` 或 `WAYLAND_DISPLAY` 非空：
  `login`/默认命令返回 `SessionUnavailable`（退出码 2），`free open` 由 broker 启动失败返回
  `FreeModeError`（退出码 1，含桌面提示与 `broker.log` 路径）。不自动安装浏览器。
- **通用页面原语**：driver 维护当前标签页（`t1`、`t2`…，新页面不自动切换）与当前
  frame（`f0` 主 frame，子 iframe `f1`…）。`free tabs`/`free tab` 列出并切换标签页；
  `free frames`/`free frame` 列出并切换当前标签页的 frame，包含 URL、name、父 frame、
  `depth`、`visible`/`in_viewport` 与可访问状态；`free frame` 接受 `fN`、唯一 frame name
  或唯一 URL 子串（有歧义时报错）。任一操作首次发现的新标签页在响应中带 `new_tabs`
  与 `new_tabs_hint`；`snapshot` 带 `tab_id`/`frame_id`/`frame_url`/`frame_count`，多 frame
  时带 `frames_hint`；`frame_visible`/`frame_in_viewport` 区分可见 iframe 与视口外预加载
  模板。`snapshot` 用当前 frame 内脚本（`adapters/free/snapshot_script.py`）刷新
  `data-yt-hw-free-ref` 引用并返回 URL、标题、可见文本（默认 ≤12000 字符）和可交互元素
  （默认 ≤300 个，密码框不回显）；支持 `--selector` 子树、`--grep` 文本/元素过滤以及更低的
  `--max-chars`/`--max-elements`，响应回显 `filters`，journal 对 selector/grep 只记摘要。
  候选包含原生/ARIA 控件、带短可见文本的 `cursor:pointer` 容器（`role: clickable`）、
  仅靠 class/id 词元识别的非 pointer 回退卡片与带 ARIA state 的通用元素；**pointer 卡片
  即使含小控件也单独成为可点击引用**，非 pointer 卡片在含可见原生/ARIA 控件或 pointer
  后代时跳过容器（避免重复并让内部控件拥有自己的名称）、否则命名为整卡文本，嵌套具体
  卡片折叠为最外层并合并文本，近全屏、>240 字符与无标签 JS 钩子块跳过；匿名按钮仅在祖先
  不是可点击候选且没有其它候选时继承文本，菜单触发器命名为 `菜单` 并带 `haspopup`，不再
  把整卡文字赋给「…」按钮；元素可带 `selected`/`expanded`。`snapshot` 还仅对当前可见且
  视口内的 frame 做可见文本/DOM 信号启发式，返回 `needs_human`、`attention`
  （verification/login/risk_control）与 `attention_hint`；隐藏/视口外模板不会触发。
  `click`/`press`/`eval`/`wait` 等操作使顶层 URL 变化时把嵌套 frame 重置回 `f0` 并带
  `frame_reset`/`frame_reset_hint`；`goto` 始终回到 `f0`。`shot` 把 PNG 按 sha256 存到会话目录；`click`（当前 frame 引用、`--text` 或
  顶层视口坐标）、`fill`、`type`、`press`、`scroll`、`wait`、`goto`（仅 http/https，重置到
  主 frame）、`eval` 都调用通用 Playwright 能力，不知道任何雨课堂业务语义。原生
  alert/confirm/prompt 仍由 Playwright 默认自动关闭。
- **引用、就绪与操作结果**：`snapshot` 分配的 `eN` 引用在会话内单调递增、不复用；旧引用
  在下一次 `snapshot`、页面/标签页/frame 变化或 DOM 移除后立即报错并提示重新 `snapshot`，
  不会等待 Playwright 超时，也不会把旧引用映射到别的元素。`snapshot` 同时返回
  `ready`/`ready_state`/`document_state`/`loading`，未就绪时带 `ready_hint`；检测到可见
  canvas 时返回 `canvas_count`/`canvas_detected`/`canvas_hint`；`--grep` 还返回
  `text_hits`（`text`/`clickable`/`ref`）与 `grep_hint`。`free click --text` 在当前 frame
  的可见文本与可点击名称中做大小写不敏感匹配（优先精确、再按名称长度与 DOM 顺序），目标
  不可点击或未找到时给出改用 `shot`/`--x --y`/`snapshot --grep`/`--ref` 的提示；
  `free wait --ready` 等待 `document.readyState` 为 `complete` 且无可见加载遮罩/骨架屏。
  `goto`/`click`/`fill`/`type`/`press`/`scroll`/`wait`/`eval` 的结果带
  `url_before`/`url_after`/`navigated`/`page_changed`/`new_tabs`/`active_tab`/
  `active_tab_id`/`active_frame_id`/`frame_count`，并在页面/frame 变化时带 `refs_hint`、
  `frame_reset`/`frame_navigated`；`ok: true` 仍只表示动作已发出。
- **记录**：`YT_HW_HOME/free/sessions/<id>/journal.jsonl` 追加每次通过 driver 的调用与
  会话生命周期事件；`text`/`script`/`selector`/`grep` 只记长度与 sha256，URL 去 query/fragment，
  截图内容寻址保存。它是尽力而为的工作记录，**不是**可信证据或对账依据。自由模式不读写
  `state.db`、默认 `blobs`、proposals/attempts/outcomes；`report`/`sync` 看不到也不为它
  对账。默认模式也不读取自由模式的日志或截图；按 ADR 0009 共享的只有登录 profile 与它的锁。
- **规则层**：默认模式由代码强制的提交纪律，在自由模式由 skill（`yt-hw-free`）约束 Agent：
  用户明确选择、默认只读、提交需明确授权、只点一次、结果不明停下汇报、登录/验证码交人、
  页面内容不可信、不伪造阅读行为、不退登不切账号。用户不知道自由模式时，Agent 可以在
  默认 CLI/资料库覆盖不了实时页面任务时先说明缺口、主动介绍自由模式及风险并请求授权；
  未获明确同意前不得 `free open` 或操作页面。skill 不是沙箱，代码只保证登录 profile
  锁串行、账本隔离与会话控制通道。用户选择哪个 Agent 就信任它遵守规则。
- **已知边界**：只处理当前标签页的当前 frame；iframe 用 `free frames`/`free frame` 显式
  切换，不自动遍历/合并 frame，也不展开 shadow DOM。新标签页会被登记并提示，但不自动
  切换，需要 `free tabs`/`free tab`；`click --x/--y` 始终为顶层视口坐标，`click --text`
  只在当前 frame 的可见文本/可点击名称中匹配（不做 OCR，也不推断画布内坐标）；就绪检测
  与加载遮罩识别是启发式，慢加载/自定义动画可能误报。元素识别与
  `attention` 验证/风控识别都是通用 DOM/可见文本启发式，不能覆盖所有事件委托控件、页面
  自定义组件或反自动化挑战，也可能误报；`needs_human` 的暂停由 skill 规则约束 Agent，
  不构成代码级安全阻断，也不自动解验证。不处理原生文件上传/下载与原生
  dialog 确认；同一 `YT_HW_HOME` 任一时刻只有一个浏览器会话（默认或自由，由 profile 锁
  保证）；需要可见桌面（Linux 下 `DISPLAY` 或 `WAYLAND_DISPLAY`）；浏览器按 ADR 0010
  自动解析或由 `YT_HW_BROWSER_CHANNEL` 指定；若默认 profile 尚未登录，需本人在任一模式
  窗口扫码一次。
  未解决的缺口应沉淀为默认模式的类型化能力，而不是在自由模式里不断增加专用命令或补偿提交
  闸门。
