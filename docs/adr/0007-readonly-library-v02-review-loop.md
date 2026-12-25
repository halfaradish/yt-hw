# ADR 0007：v0.2 复习闭环——练习资源、可读题面、主动回忆与快照

- 状态：已采纳并实现（只读资料库复习域；不改变作业提交路径）
- 日期：2026-12-25
- 关联：[ADR 0006](0006-readonly-library-m3-practice-review.md)、
  [课程资料库](../library.md)、
  [资料库 skill 契约](../../skills/yt-hw-library/references/cli-contract.md)

## 背景

M3 已把传统练习的原始响应归档、把明确揭示的官方答案分类为证据，并离线提供练习列表和
复习查询。但 M3 的题面只做去标签预览：动态字体 span 是 `[动态字体]`，题干/选项图片只
是 `[图片]`，因此不能作为完整可读的复习材料；同时复习只“读”，没有主动回忆、评分、
复习安排和可回看的个人错题记录。本次在只读资料库域内补齐一个本地闭环，不改变作业求解、
复核或提交能力。

## 决策

### 1. 练习字体与题干图片是独立、受预算的资源角色

- 只处理该练习原始响应里实际引用的 `data.font` 与题面/选项 HTML `<img src>`；不从任意
  HTML 猜测地址，不跟随页面超链接。
- 角色白名单独立于资料资产：练习字体只允许 `fe-static-yuketang.yuketang.cn`，练习图片只
  允许 `rain-oplat.xuetangx.com`。复用 `HttpLibraryDownloader` 的无 Cookie 流式 GET、
  HTTPS/无 userinfo 校验、每跳重定向校验、5 次上限、单文件/总字节/资源数预算和内容寻址
  blob 写入；与课件/附件共用同一份同步预算。
- URL 只在内存中的 `ExerciseResourcePlan` 存在（`repr=False`），下载前按角色校验。持久化
  只存 `source_host`、URL 的 SHA-256 指纹、状态、错误码、blob 哈希/大小/媒体类型。不再
  保存来源 URL，不输出到 JSON、报告、日志或导出。
- 重复资源 URL 在同一练习内共享一个 `asset_id`；每个题目按出现顺序引用
  `{ordinal,label,asset_id}`。字段大小/类型异常 fail closed，不把响应正文或 URL 当图片。
- 实测字体 URL 的基名含每次响应重新生成的 32 位十六进制 token（主机/路径前缀稳定），
  URL、字体映射与密文可随响应一起变化。字体身份保持**完整 URL 指纹**：URL 相同才复用，
  token 变化一律视为新字体来源并重新下载、用本次响应对应的字体重解码，旧资源由新计划
  替换。token 和 query 不做规范化，也不按角色/TTL 跨 URL 复用字体。
- 曾评估把 token 规范化后长期复用字体；真实只读回放发现旧字体仍能把新密文解成看似正常
  的汉字，文本变了且 `text_decoded=true`，仅检查解码异常会漏掉这种静默错字。因此该优化
  被否决：宁可重下字体，也不能跨加密变体缓存映射。复用的文本是错误课程内容的风险高于
  带宽成本，故维持资源级预算并只复用 URL/指纹完全相同的就绪资源。

### 2. 归档后解码，失败保留明确占位

- `library sync` 先归档并下载资源，再将已就绪字体字节显式传给离线练习解析器；解析器仍
  不自行联网。使用已有内置轮廓索引 `OutlineFontDecoder` 解码
  `xuetangx-com-encrypted-font` span，题面、选项和搜索都使用解码文本。
- 字体缺失/未就绪、TTF 不可识别、未知非 ASCII 密文字符、HTML 解析失败等都不会让整份
  练习失去已脱敏预览；该字段回退到 `[动态字体]`/`[图片]` 占位，题目或报告标
  `text_decoded=false`，字体解码失败记 `exercise_font_decode_failed` 资源/节点 issue。
  不以个人历史或猜测填充答案/文本。
- 练习提取版本 bump 为 `library-exercises-v2`。当前题面/图片语义可随同步替换；官方证据
  仍 append-only，其 ID 绑定提取器版本与新状态。旧 M3 行通过 schema v4 迁移可读，迁移
  默认 `text_decoded=0`、`images_json=[]` 表示旧预览尚不可信为完整文本；重同步后生成 v2
  证据与当前行。
- `library export` 只把 `ready` 的练习图片复制到 `practice/media/<asset_id>.<ext>`，在
  `review.json` 给相对 `export_path`，在 `review.md` 用相对 Markdown 链接；不导出字体原件、
  原始响应、快照、回忆尝试或任何 URL。解密文本在导出前也按不可信课程数据处理。

### 3. 主动回忆默认只出题，显式动作才揭示答案

- 新命令 `yt-hw library recall` 离线读取当前练习：
  - 无 `--review-id`：只返回到期（新题或已到期）且有可用官方键的题。序列化结果不含
    `official_key`、`official_evidence_id`、`attempt_history`。不可评分题不进队列，
    只通过 `review --only-with-key`/`--reveal` 查看原因。
  - `--review-id <exercise_key>#<problem_id> --answer ...`：才调用纯领域评分函数，与当前
    官方键比对；提交后返回是否答对和官方证据。判断/单选接受官方值、选项 key 或对应选项
    文本（判断还接受常见真/假写法）；填空按空位顺序提交，允许官方已归档的替代值，忽略
    多余空白，默认不区分 ASCII 大小写，只有观察到 `case_sensitive=true` 的空区分大小写。
    该评分是学习自测，不是平台评分器，不产生平台请求。
  - `--reveal`：显式揭示当前证据；无键时返回 `null` 和原因，不写尝试。`--answer` 与
    `--reveal` 排斥，空位数量或答案格式错误不落库。
- 每次有效提交只追加 `library_recall_attempts`，绑定当前 `official_evidence_id` 与
  `grader_version=library-recall-v1`。它属于资料库复习域，不调用网关、求解器、策略或作业
  提交用例，不写作业 attempts/proposals。
- 不使用可变计时器或隐藏模型：到期由尝试序列确定性推导。新题为到期；最后答错 10 分钟后
  可重试并清零连续正确；连续答对间隔为 1、3、7、14、30、60、90 天，之后保持 90 天。
  `--include-not-due` 仅供显式查看/补答，不改变队列默认“到期才出现”。

### 4. 观察快照只追加，去重按语义而不是原始字节

- 每次成功分类后，为练习生成规范化观察快照并写入
  `library_exercise_snapshots`：`snapshot_id/snapshot_sha`、练习/课堂/节点与标题、当前
  `raw_sha`、`observed_at`、提取器版本、题目计数，以及每题的类型、当前状态、题面/选项/
  空位/图片引用、当前官方证据和个人历史。
- `snapshot_id` 由去掉时间与原始响应哈希后的规范化语义内容哈希得到；自增表用
  `INSERT ... ON CONFLICT DO NOTHING`。重复同步若语义未变不新增行；原始响应因签名轮换
  或仅观察时间变化不会制造噪音。个人历史/状态/题面等变化会产生新快照，旧快照不删除、
  不更新，未来同步不会改写历史。
- 当前视图可替换，快照和回忆尝试表由 SQLite 触发器拒绝 UPDATE/DELETE；官方答案证据表
  维持原有 append-only 保证。
- `library history` 按时间倒序展示快照（含题面、个人历史、官方答案引用）及最近回忆尝试；
  `--wrong-only` 只筛含错误个人结果（`is_right=false`）的快照和答错的回忆尝试。快照只在
  本机，不进入 `export`，避免把个人记录默认带到分享包。

## 数据与迁移

SQLite `SCHEMA_VERSION=4`，只追加第 4 步迁移，不改写 v1–v3：

1. `library_exercise_problems` 追加 `text_decoded`（默认 0，fail closed）和
   `images_json`（默认 `[]`）。
2. 新表 `library_exercise_assets`：按练习绑定已计划/就绪的字体和图片元数据；计划替换时
   仅兼容指纹的 ready blob 被复用。
3. 新表 `library_exercise_snapshots`：语义幂等观察及 append-only 触发器。
4. 新表 `library_recall_attempts`：外键绑定官方证据，append-only 触发器。

领域保持 I/O-free：评分、调度规则在 `domain/rules/library.py`；`LibraryService` 组合资源
计划、下载、解码、快照与回忆用例。接口层只做 JSON/人类输出，不接触 URL 或 SQLite。

## 边界与未承诺事项

- 不把 `my_answer(s)`、`attempt_history` 或回忆自测结果当官方答案；只有明确揭示状态的
  `user.answer(s)` 可成为证据。
- 不绕过登录/验证、不新增写接口、不提交作业、不读取旧式考试/在线课件内嵌题答案，也不
  下载视频。
- 不保证所有字体都可识别、所有图片都在预算内或站点未来仍使用相同主机；失败/延期保留
  明确状态与安全占位，等待下一次显式 `sync` 重试，不循环绕过限制。
- 回忆评分覆盖已归档官方键的常见本地等价写法，不承诺与平台判题逐字符一致；平台写入型
  活动与本题库无关。
- 导出只含已就绪练习图片与规范化复习材料；不承诺原始字体/HTML 可离线再解析，也不把
  快照或回忆记录当作导出内容。

## 验证

默认检查不访问网络，全部使用合成 ID、合成课程文本、OFL 测试字体样本和 `.invalid`/
保留测试域名：

- 解析规则/资源计划：URL 哨兵不进模型/JSON，字体解码与无效/未知密文 fail closed，图片
  引用顺序和共享资源去重。
- 仓储/迁移：schema v3 旧行升级后保留内容、v4 三表触发器拒绝 UPDATE/DELETE、快照语义
  去重、资源 ready 复用与指纹变化重计划、回忆尝试外键。
- 服务/导出/CLI：字体/图片归档和预算隔离、失败重试、无 URL 的 DB/报告/导出、复习可读
  文本与图片相对链接、`recall` 不泄题/显式提交评分/调度/揭示、快照在历史变化时追加而
  旧行不变，以及作业表余额为零。另覆盖字体 token 变化生成新身份并强制刷新、相同 URL
  复用，以及 `downloaded_assets/reused_assets` 同时统计资料资源和练习资源的合计语义。
- 真实只读验证仅在临时 `YT_HW_HOME` 副本进行，只采集聚合计数，结束后删除临时数据；
  原始课程/账号/题目/URL 不进入仓库、测试、文档或最终回复。

## 被否决的备选

- **导出时临时下载或把远程 URL 交给 Agent**：依赖网络、暴露签名地址并破坏离线可审计；
  改为同步时受控归档、内容寻址引用。
- **直接在当前题上覆写个人作答/复习状态**：无法回看错题，且会把官方证据与个人历史混表；
  改为独立追加表和语义快照。
- **在 recall 默认输出带答案，让 Agent 隐式检查**：会破坏主动回忆并扩大题面答案暴露；
  改为显式评分/揭示动作后才返回证据。
- **引入可变间隔重复调度器或第三方学习服务**：超出本地只读边界；先用确定性规则从追加
  尝试推导，需要更复杂算法时另行 ADR。
