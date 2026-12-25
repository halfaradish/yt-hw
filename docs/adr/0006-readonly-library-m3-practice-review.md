# ADR 0006：只读课程资料库 M3——传统练习官方证据与复习查询

- 状态：已采纳并实现（M3 传统练习；字体/图片占位与复习由
  [ADR 0007](0007-readonly-library-v02-review-loop.md) 扩展；旧式考试跨域结果仍延期，
  M4 视频未实现）
- 日期：2026-12-25
- 依据：[ADR 0004](0004-readonly-library-m0-contracts.md)、[ADR 0005](0005-readonly-library-m1-m2.md)

## 背景

ADR 0004 冻结了传统练习（`leaf_type=6`）的字段/状态矩阵，并明确“官方答案键与个人尝试
分离”。M3 在中国时区本轮从“只保留练习目录”推进到：只读归档练习响应、按状态分类官方
答案证据、离线列出与复习查询，并把复习材料纳入导出。旧式考试的实际题目和结果位于另一
授权结果域，仍需独立 ADR/部署范围确认，不阻塞传统练习，也不进入本轮答案库。

## 决定

### 1. 独立 GET、原始响应与失败隔离

- `LibraryLeaf` 增加 `sku_id`（取 `data.sku_id`，兼容 `content_info.sku_id`）；练习的
  `exercise_id` 仍取现有叶子的 `content_info.leaf_type_id`。缺失时分别报
  `missing_exercise_id` / `missing_exercise_sku`，不猜值。
- `LibraryGateway.fetch_exercise(course, exercise_id, sku_id)` 只发 GET
  `/mooc-api/v1/lms/exercise/get_exercise_list/{exercise_id}/{sku_id}/`，携带
  `classroom-id` 与可选 `university-id`；校验数字标识和 `success=true`，返回原始字节。
  `YuketangLibraryGateway` 不持有或调用作业提交能力；`LazyLibraryGateway` 同样代理此方法。
- `sync` 只对当前 `kind=exercise` 叶子读取练习，原文按 SHA-256 写入既有 blob；在内存中
  由纯离线 `OfflineLibraryExtractor.parse_exercise` 解析。单个练习的传输或载荷失败只记录
  `exercise_fetch_failed` / `exercise_payload_invalid`，继续其余资料；登录/会话失败照旧
  终止。失败不删除此前已归档的复习视图；成功同步按当前响应替换当前题目视图。
- 旧式考试（`leaf_type=5`）、课堂活动和未知类型在 M3 仍只保留目录/元数据，不请求跨域结果。

### 2. 纯函数分类：官方字段只在明确状态下成为证据

领域规则 `classify_official_key` 不接收 `my_answer` / `my_answers`，从接口上避免个人作答
被提升为官方键。题型仅映射已观察拼写：`Judgement`、`SingleChoice`、`FillBlank`、
`ShortAnswer`；其他（例如 `MultipleChoice`）保留 `unknown`，不猜测多选题答案。

- **客观题可用官方键**：
  - `available_correct`：状态计数一致、曾作答、`is_right=true`、`is_show_answer=true`；
    Judgement/SingleChoice 只读 `user.answer` 的非空字符串列表；FillBlank 只读
    `user.answers` 的完整空位映射（数字字符串键、每空一组非空可接受字符串，覆盖
    `blank_count`/`Blanks` 全部空位）。
  - `available_revealed_exhausted`：`is_right=false`、有限上限已耗尽
    （`my_count >= count`）、`is_show_answer=true`；FillBlank 同样要求完整有效的
    `user.answers`。这是公开揭示后答案变体，不能仅保留 `is_right=true`。
- **明确缺键/不支持状态**：未作答、未揭示、答错且有剩余机会、答对无载荷、揭示状态却无
  官方载荷、耗尽但未揭示、计数/状态不一致、载荷格式异常分别有独立枚举值；主观题为
  `unsupported_subjective`，未知题型为 `unsupported_type`。任何未满足揭示/正确或耗尽
  条件时即使响应夹带类似字段也忽略；`my_answer`、`my_answers`、`content.Answer` 永不
  作为官方答案。
- **无有限次数标记**：真实响应观察到 `user.count=-1`。它表示没有有限最多次数上限，不是
  正数配额；`max_attempts` 规范化为 `null`。答对且已揭示时仍可形成正确答案键；答错时
  不能证明“耗尽”，因此不因 `-1` 产生 `available_revealed_exhausted`。其他非正/非法计数
  按状态不明处理。

### 3. 官方证据、当前视图与个人历史分表/分字段

SQLite schema v3 新增三表，旧 v1/v2 迁移不改，打开 v2 数据库前向升级：

- `library_exercises`：每份当前练习的稳定键 `classroom_id:node_id`、平台练习/SKU 标识、
  标题、`raw_sha`、分类计数与提取器版本 `library-exercises-v1`。
- `library_answer_evidence`：仅保存可用官方键的不可变证据，主键 `evidence_id` 绑定
  练习键、题 ID、状态、键载荷与提取器版本；带 UPDATE/DELETE 拒绝触发器。只更新个人历史
  或重新观察同一官方键不会新增证据；出现新键值/状态才追加新行，旧证据保留。
- `library_exercise_problems`：当前题目的题型、文本预览、选项、空位、分值、有限上限/
  已用次数、官方状态、可空官方键及 `official_evidence_id`、个人历史 JSON。替换一份练习
  的当前题视图不删除历史官方证据；节点退休后查询通过当前 `library_nodes` 过滤隐藏。
- 个人历史只取 `my_answer`/`my_answers` 的已知片段：选择列表、逐空文本与反馈、主观
  `content` 文本；不复制 `oSubject` 等未知个人结构。官方键 JSON 与历史 JSON 分开构造与
  存储，不能互相回填。复习不写作业 `exercises/problems/proposals/attempts` 表，也没有
  提交入口。

### 4. 规范化预览与 URL 边界

- `content.Body`/选项值只做有界 HTML 纯文本预览：忽略标签和 `src` 属性，图片记为
  `[图片]`，加密字体 span 记为 `[动态字体]`；不在 M3 下载字体/题干图片或尝试解码密文。
  原始响应完整保留在本机 blob，供后续版本重提取。
- 预览、选项、历史与官方键模型不保存远程 URL；导出再次验证不含 `http(s)://` 或签名参数。
  M3 不把预览声称为完整可读题干，也不声称在线课件内嵌题的答案。

### 5. 离线命令、复习筛选与导出

- `yt-hw library practice [--course ID] [--json]` 只读列出已归档练习及计数。
- `yt-hw library review [--course ID] [--exercise KEY|NODE_ID|EXERCISE_ID] [--type
  judgement|single_choice|fill_blank|subjective|unknown|all] [--keyword TEXT]
  [--only-with-key] [--limit N] [--json]`：离线返回题型、状态、官方键（若有）与个人历史
  （单独字段），从未可用键时返回 `official_key=null`。关键词只匹配标题、题干预览、选项、
  题型和官方键文本，明确不匹配个人历史。
- `sync` 报告新增练习数/失败数、客观题数、官方键数、耗尽后揭示数、缺键/主观/未知/异常数；
  `library list` 节点与全局目录展示练习摘要，便于定位下一步 `review`。
- `library export` 在存在练习时写入 `practice/review.json`、`practice/review.md`，并在
  `manifest.json` 记录 `practice` 摘要与路径；仍原子发布、拒绝覆盖、不导出 raw 练习响应。
  `review.json` 中 `official_key` 与 `attempt_history` 分字段；Markdown 明确标注“非答案键”。

### 6. 验证

- 合成夹具 `exercise_answer_fields.json` 覆盖答对、耗尽揭示、未揭示、主观与未作答；新增
  单测覆盖所有可用/缺键/异常状态、`count=-1`、字段交叉隔离、预览去 URL/密文、摘要计数、
  证据 ID 稳定与历史变化、v2→v3 迁移、证据追加只读触发器、同步局部失败/保留/恢复、
  筛选、导出与离线 CLI 不创建 Chrome profile。全部夹具、域名与内容为合成值。
- 本机隔离临时 `YT_HW_HOME` 复制已有登录 profile 做只读实机核对，结束后删除：
  附件型课程共 7 章/134 节点/79 份传统练习/271 题，分类为 259 个官方键
  （255 `available_correct` + 4 `available_revealed_exhausted`）、2 个
  `missing_wrong_remaining`（故意不读缺键）、10 个 `unsupported_subjective`，异常 0；
  题型计数 Judgement 70、SingleChoice 14、FillBlank 177、ShortAnswer 10。第二次同步
  复用全部 29 个就绪附件资源并保持计数；离线复习返回 259 键，`--type fill_blank
  --only-with-key` 为 175 题（含 4 个耗尽后揭示），导出包含 79 练习/271 题/259 键且无 URL。
  另一门 7 份纯 `ShortAnswer` 练习课程归档 7 题 0 键，`--only-with-key` 返回 0。
- 上述数量只描述该次观察，不是业务常量或成绩承诺。真实课程名、ID、题面、答案、attempt
  文本和原始响应均未写入仓库或本文档。

## 保留限制与延期

- 旧式考试的 `main_cover/external_cover/problem_results/show_paper` 与跨域授权结果域不在
  M3；`problem_results` 中的个人结果/作答也不得当成官方键。进入答案库需另立 ADR、显式
  范围与授权测试。
- M3 只验证 Judgement/SingleChoice/FillBlank 的官方载荷；未观察/未验证题型不猜键。
- 密文字体与图片未解码/下载；预览可能出现 `[动态字体]`、`[图片]`，不代表题干缺失。
- 历史为最近一次同步返回的个人反馈快照，不声称逐次提交日志或完整历史；重同步可能随用户
  新作答更新该视图。已形成的历史官方证据不可被原地改写。
- M1/M2 的课件下载、个人历史、官方答案、原始响应及导出仍是本机敏感数据；资料库无提交、
  交卷或自动做题能力。M4 视频/媒体完整下载与离线播放仍延期。
