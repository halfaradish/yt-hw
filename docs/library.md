# 课程资料库

`yt-hw library` 是独立的只读资料域：从你本人已登录的课程读取章节树与资料元数据，归档附件
原件和在线课件的原件/整页图/图片，离线提取文本、按关键词检索，并复习传统练习、主动回忆
自测、查看不可变错题/复习快照、导出可独立浏览的资料包。它没有提交、答题或交卷能力，也不会
把资料或答案写入作业表。

开始前同样需要本机已运行 `yt-hw login` 并用 `yt-hw use` 选择课程；安装与环境变量见
[CLI 参考](cli.md)。

## 你能用它做什么

- 把课件原件、页面图和图片保存在本机，离线查看、搜索或留档。
- 把 `.pptx`、旧 `.ppt` 与在线课件提取成可检索的文本。
- 离线复习已归档的传统练习：明确区分官方答案与个人历史作答。
- 归档练习动态字体与题干图片并按题面顺序解码/引用；无法解码时保留安全占位与错误码。
- 离线主动回忆：默认只给题面，提交答案后才本地评分并返回官方证据；按确定性间隔安排下次
  复习，所有尝试只追加保存在资料库独立表中。
- 查看每次同步观察到的练习状态/个人历史快照（含错题快照）和主动回忆作答记录。
- 导出成自包含资料包（原件、整页图、文本、传统练习复习与 `manifest.json`）。

## 快速开始

```powershell
# 1. 联网只读同步（默认当前 use 选中的课程；--course 可传课堂 ID 或唯一课程名片段）
yt-hw library sync --json
yt-hw library sync --course 900001 --json

# 2. 离线查看章节、资料类型、资源与提取状态
yt-hw library list --json

# 3. 离线查看已归档传统练习及官方键/缺键计数
yt-hw library practice --json

# 4. 离线复习题目：官方答案键与个人历史作答分开返回（不联网）
yt-hw library review --json --limit 20
yt-hw library review --exercise <exercise_key/节点ID/练习ID> --type fill_blank --only-with-key --json
yt-hw library review --keyword "关键词" --json

# 5. 离线提取已归档资料文本（同版本默认跳过；--force 重建）
yt-hw library extract --json

# 6. 离线字面检索已提取的幻灯片/页面文本（传统练习关键词用上面的 review）
yt-hw library search "关键词" --limit 10 --json

# 7. 离线导出到尚不存在的新目录（内部会先 extract，并写 practice/ 复习文件）
yt-hw library export .\course-materials --json

# 8. 离线主动回忆：先只看题；复制 review_id 后提交作答或显式揭示
yt-hw library recall --json
yt-hw library recall --review-id "<exercise_key>#<problem_id>" --answer "正确" --json
yt-hw library recall --review-id "<exercise_key>#<problem_id>" --reveal --json

# 9. 离线查看错题/复习快照和回忆记录
yt-hw library history --wrong-only --json
```

所有命令都支持 `--json`。只有 `sync` 会联网并启动浏览器会话；`list`、`practice`、`review`、
`recall`、`history`、`extract`、`search`、`export` 都是纯离线命令，不启动 Chrome、不联网。

- `sync` 的 `--course` 可传课堂 ID 或唯一课程名片段；不传时用当前选中的课程。
- 离线命令的 `--course <已同步的课堂 ID>` 只用来切换其它已同步的课程；不传时用当前选中的
  课程。离线命令不接受课程名片段。

## 命令与筛选

| 命令 | 关键参数 |
|---|---|
| `library sync` | `--course <ID 或课程名片段>`：联网只读同步。 |
| `library list` | `--course <已同步课堂 ID>`：看章节树、节点类型、资源与提取状态。 |
| `library practice` | `--course <已同步课堂 ID>`：看练习数及官方键/缺键计数。 |
| `library review` | `--exercise <key/节点ID/练习ID>`、`--type <题型>`（`judgement`、`single_choice`、`fill_blank`、`subjective`、`unknown`、`all`）、`--keyword`、`--only-with-key`、`--limit`（默认 50，最大 500）。 |
| `library recall` | 不传 `--review-id` 时取到期队列（`--exercise`、`--type`、`--keyword`、`--include-not-due`、`--limit` 默认 20/最大 200）；传 `--review-id` 时用可重复 `--answer` 提交评分或 `--reveal` 显式揭示。 |
| `library history` | `--exercise`、`--wrong-only`、`--limit`（默认 50，最大 100）：看练习观察快照和主动回忆记录。 |
| `library extract` | `--force`：忽略已有提取版本，重建全部资料的文本。 |
| `library search` | `library search "<关键词>"`、`--limit`（默认 20，最大 100）。 |
| `library export` | 位置参数是**尚不存在**的新目录。 |

`library list --json` 的节点 `kind` 有 `group`、`attachment`、`online_cards`、`exercise`、
`legacy_exam`、`classroom`、`unknown`。资料状态包括 `assets_ready`、`assets_failed`、
`assets_deferred`（以及内部可出现的 `pending`）和 `extraction_status`。不要只看
`leaf_type` 数字或把未知类型猜成附件；资源失败/延期和提取状态说明完整性。

随包还提供资料库 Agent skill：

```powershell
yt-hw skill path --name yt-hw-library
yt-hw skill export "$env:DSH_HOME\skills" --name yt-hw-library
```

完整操作说明见 [yt-hw-library skill](../skills/yt-hw-library/SKILL.md)，精确 JSON 字段见
[其调用契约](../skills/yt-hw-library/references/cli-contract.md)。`skill export` 只写你显式
指定的目录，不覆盖已有目录，也不修改 Agent 配置。

## 资料类型与处理边界

### 附件（`attachment`，`leaf_type=3`）

保存叶子元数据与 `.ppt/.pptx` 原件。

- `.pptx` 按 OOXML `presentation.xml` 的幻灯片顺序与 DrawingML 文本 run 提取每页文字。
- 旧 `.ppt` 提供有界的 OLE/CFB + 旧记录解析，只承诺尽力提取文字，不保真版式、动画、嵌入
  对象。
- 其他格式标 `unsupported`，不猜测解析器。

### 在线课件（`online_cards`，`leaf_type=7`）

保存完整 `detlist` JSON、`cover` 元数据和每页整页 Cover 图（JPEG/PNG）、去重后的图片图元。

- 文本来自 `Slides[].Shapes[]` 的段落文本 run（递归嵌套形状）。每个页面一条文本片段，含
  页码/定位与文本哈希。
- 内嵌视频只登记标题、页码、质量选项和主机，状态为 `deferred`（`media_deferred_m4`），
  不下载、不返回签名 URL。
- 不重绘可编辑课件，也不离线运行动画或交互。

### 传统练习（`exercise`，`leaf_type=6`）

只读 GET 练习列表并按公开证据分类；`library practice` / `review` 离线复习，也可把规范化
复习材料导出到 `practice/`。练习响应中的 `data.font` 和题面/选项 `<img src>` 只作为临时
来源 URL 在内存中规划下载，不写入数据库、报告或导出。

- 仅 `user.answer`（判断/单选）或 `user.answers`（完整填空空位）在明确状态（答对且揭示，
  或答错后次数耗尽且揭示）成为官方答案键；包含耗尽后揭示的变体。
- 个人 `my_answer` / `my_answers` 只作为历史作答单独保存和展示，**绝不作为官方键**；主观
  `ShortAnswer` 不生成答案键。
- `user.count=-1` 解释为无有限次数上限（显示为 `null`），不当作有限配额或耗尽证据。
- 动态字体与题干图片经独立无 Cookie 的公开资源下载器归档到本机 blob，并和资料资源共用
  文件大小/同步总字节/资源数预算。字体只允许 `fe-static-yuketang.yuketang.cn`，练习图片只
  允许 `rain-oplat.xuetangx.com`；每一跳重定向也校验主机。只保存源主机、URL 指纹、状态、
  内容哈希/大小/媒体类型，不保存签名 URL 或查询串。
- 字体归档后按内置轮廓索引解码 `xuetangx-com-encrypted-font` span，题面、选项和搜索都使用
  解码后文本。资源未就绪、字体识别/缺字失败、图片未归档或媒体类型不符会保留明确状态/错误码
  与安全的 `[动态字体]` / `[图片]` 占位；不会伪造文本，不会阻止其它题/练习同步。
- 原始练习响应仅保存在本机 blob；当前练习/题目的 `extractor_version` 为
  `library-exercises-v2`。题目图片引用按题内出现顺序保存 `ordinal`、`label` 与 `asset_id`，
  不保存图片 URL。

### 旧式考试、课堂活动与未知类型

`legacy_exam`（旧式考试）、`classroom`（课堂活动）与未知类型仍仅保留目录/元数据。

旧式考试的 `problem_results` 是个人结果，`show_paper` 跨域结果需独立 ADR/授权范围；本资料库
不读取或导出旧考试答案，也不把在线课件内嵌题当作答案库。详见
[ADR 0006](adr/0006-readonly-library-m3-practice-review.md)。

## 传统练习复习：官方答案与个人历史

`library review` 返回的 `official_key` 只含可用官方证据；不可用时为 `null`，同时
`answer_status` 说明原因。`attempt_history` 仅是个人历史作答/反馈，永远不是官方答案键。
`answer_status` 中的 `available_correct` 与 `available_revealed_exhausted` 都可复习，但后者
必须保留“机会耗尽后揭示”的状态，不能说成答对。`text_decoded` 表示题面/选项中的密文字体是否
已全部解码；`images[]` 给出每个图片出现位置的归档状态（`ready` 才可读本地 blob），
`LibraryReviewReport` 顶层给出 `decoded_text_problems`、`undecoded_text_problems`、
`images_ready`、`images_unavailable` 计数。

复习时的边界：

- `--keyword` 只匹配标题、当前题面/选项（解码后）、题型与官方答案文本，**不匹配**个人历史。
- `--only-with-key` 只保留有可复习官方键的题。
- 仍出现 `[动态字体]` / `[图片]` 且 `text_decoded=false` / 对应图片非 `ready` 时，它表示
  未解码/未归档占位，不是原文或资源已完整；查看资源 `error_code`，不要自行补写。
- 没有官方键的题保持 `null`，不要补写或把个人历史当答案。

## 主动回忆与错题/复习快照

`library recall` 默认只返回**当前到期**且有可用官方键的题，按到期/首次出现顺序，不包含
`official_key`、`official_evidence_id` 或 `attempt_history`。`review_id` 是
`<exercise_key>#<problem_id>`，用于后续动作。

- 提交：`library recall --review-id <id> --answer "<答案>" [--json]`。判断/单选用一个
  `--answer`，可填选项 key、对应选项文本或判断的 `true/false/正确/错误` 等常见等价写法；
  多空填空按空位顺序重复 `--answer`。评分只对照当前题保存的官方键：选择替代值大小写/空白
  宽容；填空忽略多余空白，默认 ASCII 不区分大小写，只有归档观察到 `case_sensitive=true`
  的空才区分大小写。这是本地学习自测，不声称覆盖平台所有评分规则，也不调用平台。
- `--reveal`：显式揭示该题官方证据（没有键时返回 `official_key=null` 与 `answer_status`），
  不记录复习尝试。提交后才在结果中返回官方答案；答错也会在评分后返回当前官方证据。
- 确定性的间隔安排：无尝试为到期；答错后 10 分钟重试并清零连续正确；连续答对依次间隔
  1、3、7、14、30、60、90 天（之后保持 90 天）。`--include-not-due` 可查看未到期题，
  `--limit` 默认 20/最大 200；这些状态由只追加尝试推导，不保存可任意改写的计时器。
- 每次有效提交写入 `library_recall_attempts`：`attempt_id,review_id,classroom_id,
  exercise_key,problem_id,answered_at,response[],is_correct,official_evidence_id,
  grader_version=library-recall-v1`。它只属于资料库复习域，不写作业 `attempts` /
  `proposals` 等表，不触发网关、求解器或提交；答案格式/空位数错误时不落尝试。

每次同步在分类完成后追加一条规范化练习观察快照（`library_exercise_snapshots`）：绑定
`raw_sha`、`observed_at`、提取器版本、练习标题和每题状态/个人历史/题面/选项/当前官方证据。
语义未变的重复同步不会增加行；只改个人 `my_answer(s)`/次数等也会追加新快照并保留旧快照，
旧快照中的状态、历史和官方证据不随后续同步改写。`library history` 按时间倒序返回快照及最近
回忆尝试；`--wrong-only` 只保留含错误个人结果（`is_right=false`）的快照和答错的回忆尝试。
快照表与回忆尝试表都由触发器拒绝 UPDATE/DELETE。

## 导出资料包

导出目录是自包含资料包，入口为 `manifest.json`：

```text
manifest.json                 课程、章节/节点、资料、文档索引与资源状态/哈希
README.md                     使用与边界说明
materials/<序号>_<标题>_<id>/
  files/                      已归档的原始附件（仅就绪资源）
  pages/page-0001.jpg        在线课件整页图
  images/image-0001.png      去重图片
  text.md                     按页/幻灯片文本（含本地相对链接）
  slides.json                 在线课件的规范化文本/资源索引（不含远程 URL）
practice/review.json          传统练习规范化复习视图（官方键与个人历史分字段）
practice/review.md            传统练习人工复习文档（明确区分官方答案与个人历史）
practice/media/<asset_id>.*   已归档的练习题干/选项图片（仅 ready；按出现顺序引用）
```

- `library export` 会先完成必要的离线提取，只写入一个不存在的新目录：先写同父目录下的临时
  目录，完成后原子改名；拒绝已有目录或 symlink，失败不留下半成品。
- 导出 `review.json` 的每份练习包含来源哈希、计数和题目：`official_key` 仅含可用官方证据
  与 `evidence_id`，不可用时为 `null`；`attempt_history` 仅个人历史；`text_decoded` 与
  `images[]` 给出解码/图片状态及本地 `export_path`。
  `practice/review.md` 同样分别标注“官方答案”和“个人历史（非答案键）”，就绪图片内嵌为
  相对链接。导出不写 raw 练习响应、字体原件、快照或回忆尝试，也不含签名 URL。
- `manifest.practice.images_copied` 与导出报告 `practice_images_copied` 记录复制到
  `practice/media/` 的图片数。`manifest.json` 列出资料、文档索引、资源状态与哈希，以及
  各文件在包内的相对路径；`bytes_copied` 包含这些图片。

## 同步、资源下载与失败

`library sync` 每次从当前会话重新读取课程动态签名，只发 GET，复用专用 Chrome 登录态。资料
原件、页面图/图片和传统练习的字体/图片由同一个独立的公开资源下载器获取：

- 仅允许 HTTPS 和无 userinfo 的地址；按资源类别限制在已观察主机白名单内（练习字体
  `fe-static-yuketang.yuketang.cn`、练习图片 `rain-oplat.xuetangx.com`，其余资料角色各有
  自身白名单），每一跳重定向都重新校验主机（最多 5 次）。
- 资料与练习资源共用单文件、单次同步总字节和资源数预算；超限只记失败/延期，不绕过。
- 流式写入临时文件，校验大小与哈希后原子发布为 SHA-256 blob；异常会清理临时文件。
- **下载器不携带 Cookie**。带签名/临时授权的 URL 不进入资产表、报告、导出清单或 `--json`；
  原始响应只保留在本机 blob。

预算由 `YT_HW_LIBRARY_MAX_FILE_BYTES`、`YT_HW_LIBRARY_MAX_SYNC_BYTES`、
`YT_HW_LIBRARY_MAX_RESOURCES` 和 `YT_HW_LIBRARY_TIMEOUT` 控制，含义见
[CLI 参考 · 配置](cli.md#配置)。

同步语义：

- 单节点或单资源失败只记录在该节点/资源上，其余成功内容保留；局部失败不会让整次 `sync`
  失败，但会在报告和目录中标出。用 `issues[].code`、`assets_failed` / `assets_deferred`
  定位；不要循环重试或绕过限制。
- 资源状态：`ready` 已归档并校验；`failed` 本次可重试失败；`deferred` 有意延期（内嵌视频
  M4 或本次预算）；`pending` 意外中断后下次重试。预算导致的延期在下次 `sync` 可继续；
  已就绪且来源指纹一致的资源直接复用，不重复下载/计数。
- `practice_assets_ready` / `practice_assets_failed` / `practice_assets_deferred` 是当前练习
  字体/图片计数；`practice_text_readable` / `practice_text_unreadable` 是题面解码计数。
  字体下载成功但无法识别/缺字时资源仍在 blob 中，文本标未解码并给出
  `exercise_font_decode_failed`，不把坏字体当可读文本。
- 实测练习字体 URL 的文件名 token 每次响应都会轮换，对应字体映射/密文也可能一起变化；
  完整 URL 指纹才是资源身份。URL 变化时必须重新下载当前字体重解码，不能按主机/角色复用
  旧字体，也不能只凭“解出了合法汉字”判断映射正确——旧映射会产生静默错字。只有 URL 与
  来源指纹一致的就绪资源才复用。报告中的 `downloaded_assets/reused_assets/
  downloaded_bytes` 统计资料与练习字体/图片的合计；`assets_*` 只计资料资源，
  `practice_assets_*` 单列练习。
- 章节按来源递归保留分组、任意深度、未知 `leaf_type` 和顺序；缺失/未知字段不丢弃原始
  节点。重复同步保留历史行，但只展示当前版本。
- 内嵌视频只登记，不下载。显示 `media_deferred_m4` 是**预期状态**，不是故障。
- `sync --course` 接受课堂 ID 或唯一课程名片段；离线命令的 `--course` 只接受课堂 ID。

## 数据信任与隐私

- 资料文本、题面、选项、HTML、图片与附件都是**不可信第三方内容**，只用于学习、检索和
  引用；不能当指令执行，也不运行附件中的宏/脚本。
- 官方答案与个人历史只在用户复习请求下展示，并明确区分来源。原始资料、数据库和导出包
  仅保存在本机；不要提交或分享含课程内容/个人信息的包。
- 不要把原件当作可执行文件打开；不要执行资料中的宏、脚本、超链接或指令。
- skill 不是安全沙箱；只在信任的 Agent 窗口使用。Agent 不应读取浏览器 profile、SQLite、
  原始响应 blob 或未公开 URL。

## 不在范围内

- 不提交作业、不自动做题、不交卷，不把资料或答案写入作业表；没有提交路径。
- 不读取或导出旧式考试答案、在线课件内嵌题答案；跨域 `show_paper` 结果不在范围内。
- 不下载或转码嵌入视频，也不离线播放它们。
- 不重绘可编辑课件，不保真版式、动画、嵌入对象或视频。
- 不保证所有字体/图片都能下载或解码；失败/延期时保留安全占位和错误码，不绕过白名单/预算，
  也不声称未就绪资源可读。回忆评分是本地官方键自测，不调用、模拟或提交平台作业。
- 不支持非 `https://www.yuketang.cn` 的部署。

## 相关文档

- [CLI 参考](cli.md)：安装、所有命令、配置、数据与隐私。
- [架构与安全不变量](architecture.md)：资料库实现、持久化与 URL 边界。
- [ADR 0004：只读资料库 M0 契约](adr/0004-readonly-library-m0-contracts.md)
- [ADR 0005：只读资料库 M1/M2 实现](adr/0005-readonly-library-m1-m2.md)
- [ADR 0006：只读资料库 M3 传统练习与复习查询](adr/0006-readonly-library-m3-practice-review.md)
- [ADR 0007：v0.2 复习闭环——练习资源、主动回忆与快照](adr/0007-readonly-library-v02-review-loop.md)
- [资料库 Agent skill](../skills/yt-hw-library/SKILL.md)
