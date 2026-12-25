# ADR 0004：课程资料库 M0——只读、分形态、答案与尝试分离

- 状态：已采纳（M0 契约冻结；M1/M2 见 [ADR 0005](0005-readonly-library-m1-m2.md)，M3 传统练习见 [ADR 0006](0006-readonly-library-m3-practice-review.md)）
- 日期：2026-12-24

## 背景与范围

M0 只验证“课程资料能否被稳定、只读、可复现地读取”，不改 CLI、不建产品表结构，也不把任何真实
课件、截图、答案、Cookie、账号或课堂标识写入仓库。验证使用当前 `yt-hw` 的专用浏览器登录态；
临时原始响应只留在本机临时目录。仓库夹具全部是合成值，域名只用 `.invalid` 保留域。

本次实测覆盖两门已选课程的两种资料形态：一门以**附件型课件 + 传统客观练习**为主，另一门以
**在线 `studentCards` 幻灯片 + 内嵌媒体/练习 + 旧式考试**为主。数量只描述当次观察，不是产品常量
或成绩保证。

## 已冻结的决定

1. **课程资料库是独立的只读能力域。** M1 使用单独的只读网关、用例与 `library_*` 表/仓储；它可以
   复用 `BrowserSession`、课程选择和内容寻址 blob，但拿不到 `YuketangGateway.submit`。不把章节、
   课件或答案键塞进作业的 `exercises/problems/proposals/attempts`。
2. **章节树按来源原样保存，再规范化。** 不把 `leaf_type` 数值写死成封闭枚举，不丢弃无
   `leaf_type` 的分组节点或未知类型；叶子的来源原始响应按哈希保存，规范化视图可重建。
3. **至少两种课件适配器，不能假装它们都是下载链接。**
   - 附件型：`leaf_type=3`，从 `leaf_info.content_info.download[]` 取得原始 `.ppt/.pptx`。
   - 在线课件型：`leaf_type=7`，`download` 为空、`content_info.leaf_type_id` 是 `cards_id`；
     以 `cards/cover` 与 `cards/detlist/{cards_id}` 的 JSON 作为原件，幻灯片封面图/图片/媒体为资源。
   未知类型只入库元数据并标 `unsupported/unknown`，不猜下载地址。
4. **答案键与用户尝试分离。** 只有源响应明确给出的官方答案载荷才进入答案证据；用户填写的
   `my_answer`、`my_answers`、选择结果和做题次数只留在尝试/反馈记录中，不作为答案键。
   已完成练习的答案只能用于后续的复习/检索，不形成绕过 `Proposal`、策略和人工确认的提交路径。
5. **旧式考试单独归类。** 主站 `/v/exam/cover` 只足以发现考试与揭示设置；实际题目和官方答案在
   `examination.xuetangx.com` 的授权结果域，需一次性查看令牌且一次只对当前打开的考试生效。
   它不属于 M1/M2/M3，不能混入只读 GET 的章节/附件同步；进入答案库需另行 ADR 与显式部署允许清单。
6. **视频先有实测再承诺。** 本次只看到嵌在在线课件里的 MP4，不把整门课的“视频”当作
   已存在的一类顶层叶子；M0 只做了 2 KiB Range 探测，未下载完整视频或验证转码/播放。

## 1. 章节树

### 请求与动态参数

- 选定课程后，从本次会话的 `GET /v2/api/web/classrooms/{classroom_id}?role=5` 原始响应的
  `data.course_sign` 取得当前课程的动态签名。此项当前 `parse_course_detail` 会丢弃，资料适配器必须保留
  原始响应或另外读取。
- `GET /mooc-api/v1/lms/learn/course/chapter`，参数：
  `cid=<classroom_id>`、`classroom_id=<classroom_id>`、`sign=<course_sign>`、`term=latest`、
  `uv_id=<university_id>`。使用登录会话的常规 `xtbz: ykt` / `Xt-Agent: web` 头。
- 一次探测中省略 `sign` 仍返回 200/`success=true`，**不要依赖**这个宽容行为；总是从当前会话
  取得动态签名，不复制旧脚本中的课程上下文或 URL。
- `data.course_chapter[]` 每项至少有 `id/name/order/section_leaf_list`；节点字段集合随类型变化，
  不要用固定 DTO 丢弃额外字段。

### 递归结构与实测形状

- 入口是 `section_leaf_list`；带子节点的分组节点自身**没有 `leaf_type`**，子节点在 `leaf_list`。
  是否分组看非空 `leaf_list`，不要看名称，也不要把缺 `leaf_type` 当未知可下载活动。
- 实测附件型：7 章、134 节点、最大深度 2；类型计数：分组 15、`3`=28、`6`=79、`8`=12。
- 实测在线课件型：1 章、41 个顶层节点、最大深度 1；`5`=22、`7`=3、`8`=16。
- 因此产品应按任意深度遍历并有环保护；合成夹具特意加入深度 3 与未知 `leaf_type=99`，这是
  稳健性用例，不是对平台实际出现三层结构的声称。
- 叶子可能携带 `exam` 等类型专属对象；保留原节点，不提升成公共字段。保留 `order`/父子位置和
  来源 ID；重复同步按稳定来源 ID 对账，节点消失标失效而非立即删历史。

## 2. 叶子元数据与附件型课件

- `GET /mooc-api/v1/lms/learn/leaf_info/{classroom_id}/{leaf_id}/?classroom_id={classroom_id}`，
  可带 `classroom-id` / `university-id` 头。两门课共 160 个有类型节点均 200；无类型分组不适合作
  `leaf_info` 目标。
- 附件型 `leaf_type=3`：`content_info.download[]` 每项为 `status/file_type/file_name/file_url/
  file_size/progress`。当次 28 个该类型节点共 29 项：`ppt` 13、`pptx` 16，主机
  `qn1-next.xuetangonline.com`，URL 无查询签名。重复文件在不同叶子可重复出现，存储按内容哈希
  去重，但清单保留每个逻辑引用。
- 取样 `.ppt` 与 `.pptx` 各一份，在不带 Cookie 的 HTTP 流中取前 32 字节：均 200、长度等于
  `file_size`、Content-Type 分别 MS PowerPoint / OOXML，文件魔数分别 OLE 与 ZIP。原件下载可行，
  但下载器必须流式写临时文件、校验大小/内容类型/哈希后再原子改名；当前内存型
  `HttpxDownloader` 只适合小图片/字体。
- 实际文件名为教师上传名，不具唯一性；导出路径必须清理并处理重名，不能直接拼 URL/文件名。

## 3. 在线课件型（studentCards）

`leaf_type=7` 时 `leaf_info.content_info` 的 `download=[]`、`context=""`、`media={}`，真正数据由
卡片接口返回：

- `GET /v2/api/web/cards/cover?cards_id={leaf_type_id}&classroom_id={classroom_id}`：
  `data.title/count/cover/start/end/id`，用于逻辑标题、页数、有效期。
- `GET /v2/api/web/cards/detlist/{cards_id}?classroom_id={classroom_id}`：
  `data.Title/Width/Height/Slides/Fonts/Masters/problem_results/studentProblemStatus/...`。
  当次 3 个课件分别返回 71、182、65 页，共 318 页；页面为 780×540 的 JSON 图形模型，**不是 PPTX**。
- `Slides[]` 含 `PageIndex/SlideIndex/SlideID/Width/Height/Cover/Thumbnail/Shapes/...`。图形类型
  观察到 `msoTextBox`、`msoPlaceholder`、`msoPicture`、`msoAutoShape`、`msoGroup`、`msoTable`、
  `msoEmbeddedOLEObject`、`msoOLEControlObject`、`msoFreeform`；不得只读文本而丢掉其他对象。
- 文本在 `Shapes[].Paragraphs[].Lines[].Texts[].Text`；同段还可能有 `Html` 和字体/坐标。M1 先
  保存完整 JSON 原件；提取器按版本生成“页—段—文本 run”派生行，不能把形状按返回顺序当阅读顺序。
- 每页 `Cover` 是 `qn-scd1.yuketang.cn` 上的整页 JPEG（无扩展名）；`Thumbnail` 是
  `rain-public-qn.yuketang.cn` 的 JPEG，图片图元 `URL` 是同一公共图片域 PNG。每个课件抽验首张
  Cover/Thumbnail/背景/图片：带不带浏览器 Cookie 都 200，类型正确，适合按字节保存为页面图。
  不据此声称其余 315 个 Cover 或所有字体/图片都已逐一验证。
- `Fonts[].FontFile` 原值直接 GET 在本轮返回 404，字体文件名/子集如何拼装未解；因此**离线原样
  重绘整页尚不是已验证能力**。可先交付原件 JSON、已有整页 Cover、图片/媒体引用与文本提取，
  不要声称任意页可在本地像素级重放。
- `problem_results[]`（3 个课件分别 12/16/10 条）是课件内嵌互动题，`answer` 与
  `problem_result` 在本轮全为 `null`。不得当作已揭示答案，也不得为了拿答案调用答题接口；其提交
  后的揭示条件本轮未测。

### 内嵌视频（只完成可获取性探测）

- 3 个课件中 `playurl/playurls/file_type=1` 的媒体图形共 10 个，均指向
  `ali-cdn.xuetangx.com` 的 `.mp4?auth_key=...`；`playurls` 含 `quality20`、`quality10` 两组候选，
  每组一个 URL。链接是临时/不透明访问地址，**不能作为资源身份、日志或夹具**；身份用课件 ID、
  页码/图形 ID 与内容哈希。
- 对 10 个 `playurl` 在不带 Cookie 的 HTTP 下发 `Range: bytes=0-1`：全部 206、`video/mp4`、
  单文件约 45–114 MB，总量约 770 MB。URL 看起来带鉴权参数，当前可访问不代表长期有效或允许
  脱离页面使用；完整下载、续传、转码、字幕、离线播放均未验证。
- 10 个片段是课件内嵌媒体，不是独立的视频课程节点。M4 需先决定是否只归档这些片段及字幕，
  再实现独立流式下载器、可配置总量/单文件预算、临时文件与恢复；不得把当前 770 MB 当全课程上限。

## 4. 已完成练习的答案证据

### 4.1 传统练习（`leaf_type=6`）

- `GET /mooc-api/v1/lms/exercise/get_exercise_list/{exercise_id}/{sku_id}/`（请求头带
  `classroom-id`、`university-id`）在全部 79 个练习叶子均 200，共 271 题：
  Judgement 70、FillBlank 177、SingleChoice 14、ShortAnswer 10。
- 当前账号状态（会随作答变化）：判断 70 全对；单选 14 全对；填空 171 对、6 错；主观 8 错、
  2 未作答。不是排名或普遍平台统计。
- **官方答案字段按题型和状态不同**：
  - 判断题、单选题答对：`user.answer` 是字符串列表，另有 `user.my_answer`；当次 84 题。
  - 填空题答对：官方载荷是 `user.answers` 字典（空位号 → 可接受字符串列表）；当次 171 题。
  - 填空题答错且机会耗尽：4 题 `is_right=false`、`my_count=count`、`is_show_answer=true`，
    且 `user.answers` 仍给出该空的一组可接受答案。因此**不能只保留 `is_right=true` 的答案**，也
    不能把 `is_right=false` 的整题一律丢弃；该字段是公开揭示的答案变体证据，不是用户作答。
  - 错且仍有剩余机会的填空：只有 `my_answers`、没有 `answers`，无官方键；剩余 1 次的题不得
    通过重交或模拟提交“探答案”。
  - 主观 `ShortAnswer` 即使 `is_show_answer=true` 也没有 `answers`；不纳入客观答案库。
  - `user.my_answer` / `user.my_answers`（逐空 `{answer,is_right}`）都可能是用户的错误填写，
    只能作为历史尝试/反馈，绝不能因字段名含 answer 就入答案键。
- 合计 259 题有可验证的官方答案载荷（255 答对 + 4 次耗尽后揭示），2 题客观答错但无键；其余
  10 题为主观不纳入。计数仅用于验证规则，M3 实现必须按字段与状态判断而非比对这些数。

### 4.2 旧式考试（`leaf_type=5`，独立来源）

- `GET /v/exam/cover?classroom_id={classroom_id}&exam_id={leaf_type_id}`（主站）在 22 个旧考试
  均 200；当次 `show_answer=true`、`show_score=true`、已完成状态含 `result.status=4/5`，其中
  多个既有客观分也有主观分，主观题仍可能是待人工/已完成给分。此元数据**不是答案**。
- 打开已完成考试结果需正常页面的 `POST /v/exam/gen_token` 生成一次性查看凭据；随后浏览器打开
  `examination.xuetangx.com/login?...` 换会话并跳转 `/result/{exam_id}?isFrom=2`。这是**跨域结果域**
  的浏览授权，不是交卷；M0 未调用 `problem_apply` 或任何答题/提交接口。
- 结果域会话 Cookie 可用时，可 GET：
  - `/exam_room/problem_results?exam_id={exam_id}`；
  - `/exam_room/cover?exam_id={exam_id}`；
  - `/exam_room/show_paper?exam_id={exam_id}`。

  直接无 Cookie 请求返回 401。访问令牌只授权最近打开的那一场：随后另一个考试返回
  `errcode=10006`、空数据，必须逐场通过主站 UI/令牌流程重新授权，不能并发或永久持有。
- 样本 A：全单选 16 题，16 条 `problem_results`（15 对、1 错、全有个人作答），`show_paper` 的
  `Answer` 16 条非空，均为单字母字符串列表；`problem_results.result` 是个人选择，不是官方键。
- 样本 B：9 题 = SingleChoice 6 + ShortAnswer 3。`show_paper` 仅 6 条单选有非空 `Answer`；
  3 条 ShortAnswer 的 `Answer` 为空字符串。`problem_results` 为个人结果/得分，不能替代官方键。
- 没测多选、判断、填空等旧考试题型；不假设它们形状相同。主站 `show_answer=true` 并不等于任一
  客户端可无令牌读取外部答案；跨域域名也不在当前 `UnsupportedDeployment` 的白名单内。

## 5. 存储、网络与隐私边界（M1 直接采用）

- **原始优先**：章节/叶子/卡片/练习/考试响应按内容哈希进 blob；规范化行记录来源与观察时间。
  原始响应可能含个人答题和教师内容，只存在本机用户数据目录，不写入仓库、日志或发送给 LLM。
- **网络分角色**：只读元数据源 `www.yuketang.cn` 复用现有已登录会话；公共附件/图片/媒体走
  独立 GET 下载器，逐类允许主机且**不带 Cookie**；结果域 `examination.xuetangx.com` 需独立会话
  与显式范围，不能拿普通下载器去访问或转存 URL 中的临时授权串。任何新主机都要通过 adapter
  明确列出并测试，不能把任意 `file_url` 变成开放代理。
- 对 `file_url/playurl/Cover` 不把带签名 URL 当永久身份；导出清单记录资源的内容哈希、来源
  位置与抓取状态，签名 URL 只在当次抓取使用并脱敏。
- 失败语义：单节点/单资源/单页失败要能定位，不能把空响应当“无资料”；遇到 401/403、滑块、
  跨域未授权或未知格式时停止对应来源并保留已取得成功结果。

## 6. M0 明确没有验证 / 不承诺

- 不验证其他学校部署、其他账号角色、教师端；不泛化到所有 `leaf_type`、所有年份或新课程。
- 不验证在线课件嵌入题的作答、提交、自动批改或答案揭示；本轮它们全未作答，不用于答案库。
- 不验证 .ppt/.pptx 的最终文本/备注/动画保真提取；M1 先保存并下载原件，提取器在 M2 单独做。
- 不验证整套视频下载、转码、播放或字幕；只有 10 个片段的 2 KiB Range 证据。
- 不验证全部页 Cover/全部图片/字体；只抽样验证域、状态与类型。
- 不实现 CLI、`library` 包、迁移、skill 或导出；本 ADR 与合成夹具就是 M0 的出口产物。

## 7. 对后续里程碑的约束

- **M1**：先实现只读章节/叶子契约与两形态发现，`sync` 不把所有类型都视为可下载文件；未知类型
  留在清单。先保存学生卡片完整 JSON 与附件原件，建立流式下载与导出清单，不承诺重建在线课件。
- **M2**：附件型做原件/文本/页面派生物；在线课件优先用 Cover 页面图 + JSON 文本 run 形成带页码
  引用。嵌入媒体可作为列出的资源，但完整下载按 M4 的单独实测推进。离线重放字体仍未解，不纳入
  M2 验收硬条件。
- **M3（已实现，见 ADR 0006）**：先做传统练习的字段/状态分类和复习查询；旧考试跨域授权候选单独 ADR/范围确认，
  不阻塞传统练习，也不默认并入答案库。无论来源，资料库都没有提交能力。
- **M4**：新增可恢复流式下载器、媒体预算与哈希验证后，才可声称“视频抓取”；当前只可标
  “已发现、Range 可读、完整归档未验证”。

## 8. 去标识化契约夹具

- `tests/fixtures/library/chapter_tree_attachment.json`、`chapter_tree_cards.json`：章节递归、
  动态字段与未知类型。
- `tests/fixtures/library/leaf_info_samples.json`：附件型、练习、在线课件、旧考试、课堂节点。
- `tests/fixtures/library/student_cards_sample.json`：Cover、detlist、文本/图片/媒体形状、
  未作答内嵌题、`playurls` 质量候选。
- `tests/fixtures/library/exercise_answer_fields.json`：官方答案载荷与用户尝试/反馈的区分矩阵。
- `tests/fixtures/library/legacy_exam_review.json`：主站封面元数据、外部结果、个人作答与官方
  `Answer` 的区别。

夹具只保留验证契约所需的字段和合成值；ID 均为虚构，域名为 `.invalid`，URL 参数替换为
`REDACTED`，不包含真实姓名、学号、课堂 ID、问题文本、答案、Cookie、字体或二进制内容。
