# ADR 0005：只读课程资料库 M1/M2 实现

- 状态：已采纳并实现（M1 元数据/原件归档与 M2 文本/检索/导出；M3 传统练习见 [ADR 0006](0006-readonly-library-m3-practice-review.md)，旧式考试与 M4 仍延期）
- 日期：2026-12-25
- 依据：[ADR 0004](0004-readonly-library-m0-contracts.md)

## 背景

ADR 0004 冻结了课程树、两种资料形态、附件原件、在线课件、答案边界和媒体延期。本记录固定
M1/M2 的产品分层、持久化、安全预算与提取边界，避免把“已归档”误当“完整可编辑重放”。

## 决定

### 1. 独立只读能力域与惰性浏览器

- `application.usecases.library.LibraryService` 只依赖新端口 `LibraryGateway`、`LibraryStore`、
  `ResourceFetcher`、`ContentExtractor`、`Clock`、`BlobStore`。不引用作业提交网关或答案/
  尝试规则。
- `YuketangLibraryGateway` 只有 GET：课程列表/详情、动态签名 + 章节树、`leaf_info`、
  在线课件 `covers/cover` 与 `cards/detlist`。每次同步重新读取 `course_sign`，缺失直接
  报错，不复制旧签名。HTTP 401/403 转登录错误，非 200/非法 JSON/业务失败明确报错。
- 组合根把 `YuketangLibraryGateway` 包在 `LazyLibraryGateway`：离线 `list/extract/search/
  export` 不触碰会话、不启动 Chrome；首次真正需要网络的 `sync` 才启动既有登录 profile。
- 学习资料域使用新 `library_*` 表，不写作业的 `exercises/problems/proposals/attempts`。

### 2. 可重建视图、原始证据分离

- `library_chapters` 与 `library_nodes` 按稳定来源 ID upsert，旧版本标 `is_current=0` 保留，
  当前顺序按 `chapter_position` 与数值化的 `position_path` 确定，保留空章节、任意深度分组、
  节点顺序与来源原始对象。`leaf_type` 只决定已知类型；非空 `leaf_list` 是分组，未知值保留
  `unknown`。
- `library_materials` 是附件型/在线课件当前资料；`library_assets` 是逐资源计划与状态
  （`pending/ready/failed/deferred`），不保存源 URL，仅保存角色范围主机、来源指纹、预期
  大小、SHA-256 blob、实际大小/媒体类型/错误码。资源按稳定 ID 对账，过期计划删除，已
  `ready` 且指纹未变的资源跨同步复用。
- 原始章节、叶子元数据、在线课件 `detlist` JSON、封面元数据和下载原件都写入既有
  `FileBlobStore`。`raw_sha` 是原始响应/原件在本地 blob 的精确字节哈希；`content_sha`
  是去掉临时 URL 后的规范化内容哈希。带签名的媒体/图片 URL 只存在于受保护的本机原始
  blob；领域模型的 URL 字段 `exclude=True`，不会出现在 `--json`、资产表或导出清单。

### 3. 公开资源下载与预算

- 附件、整页 Cover 图、图片使用独立 `HttpLibraryDownloader`，除角色对应的精确主机
  白名单（与 ADR 0004 观察一致）外不请求；拒绝 HTTP、userinfo、非 443 显式端口、尾点
  主机和未知主机。每次重定向重新解析/校验目标，最多 5 跳。内嵌媒体不进入可下载白名单。
- 一个 `sync` 复用单个无 Cookie 池化 HTTP 客户端（不读取浏览器 Cookie、不传
  Authorization；TLS 连接复用避免每张图重新握手）。下载响应按块计数并限制字节，有
  `Content-Length` 时核对精确长度，拒绝空体；`put_stream` 写同目录临时文件、计算哈希、
  fsync 后原子改名，失败清理临时文件。
- 预算在一次 `sync` 的全部资料间共享：`YT_HW_LIBRARY_MAX_FILE_BYTES`、
  `YT_HW_LIBRARY_MAX_SYNC_BYTES`、`YT_HW_LIBRARY_MAX_RESOURCES`、`YT_HW_LIBRARY_TIMEOUT`。
  资源不足标记 `deferred` 与预算错误码，下次同步从剩余资源继续；已就绪复用不耗预算。
  单个下载/元数据失败不删除其它成功资源，也不把整次同步伪装为完整；`issues` 报告稳定
  错误码，不报告 URL。
- 在线课件内嵌媒体只按页码、标题、质量选项和主机登记为 `deferred`
  （`media_deferred_m4`），M1/M2 不请求视频，不声称完整 M4 能力。

### 4. 派生文本与失效

- `library_documents` 每个可读页/幻灯片一行：稳定 ID、资料/资产外键、页序、定位
  （`slide:N`/`page:N`）、页码、文本、UTF-8 SHA-256、提取器名与创建时间。
- 兼容版本 `LIBRARY_DOCUMENT_VERSION = "library-docs-v1"`。同版本已完成资料默认跳过，
  `--force` 重建。规范化内容未变时只更新原始 blob/哈希，保留提取文本与资源；内容改变
  或新资源下载成功使旧文档/提取状态立即失效，避免检索命中过期文本或缺失封面映射。
- `.pptx` 用标准库 `zipfile`/受限 ElementTree：检查 ZIP/必需部件与条目、XML 大小上限，
  解析 presentation 关系顺序和 DrawingML 文本 run（同段 run 合并、段间换行），不保留版式。
- 旧 `.ppt` 实现有界 Compound File 读取（FAT/迷你流/目录）及旧二进制容器中的 UTF-16LE
  或 GB18030/回退文本原子，尽力提取页序文本。它不解析字体/版式/动画/嵌入对象，也不保证
  含损坏流或加密文件的成功；保持 `failed` 或 `unsupported` 可见。
- 在线课件读取 `studentCards` 原始 JSON 中每页文本 run 并递归嵌套形状；对重复图片 URL
  按首个出现去重。保留 318 类真实页面中的空白页/图片页为空文本页，不调用平台交互。
  内嵌题不提取答案键，全部未作答。

### 5. 离线检索与导出

- `search` 纯本地字面子串匹配（ASCII 大小写不敏感），返回命中总数与有限条数：资料/节点
  ID、标题、类型、定位、页码、片段、文本摘要。不调用 LLM、不做语义补全。
- `export` 必须指定不存在目标（也拒绝存在的 symlink），自动做同版本提取。先在目标父目录
  建临时目录，复制已就绪资源原件、整页图/图片，生成 `text.md`、在线课件规范化
  `slides.json`、`README.md`、`manifest.json` 后原子改名；失败清理。
- 清单只包含相对路径、哈希、状态/错误码、章节树与资料/文档索引，不含签名 URL、原始
  `detlist` 或可执行内容。文件名经 NFKC、非法字符/目录穿越/保留名清理并保留稳定序号；
  同一内容被多个逻辑节点引用时保留各自引用。导出内容是可读副本，不声称重编辑或平台同步。

### 6. 存储迁移

- 保持已发布迁移不可变；新增 v2 迁移只增加表/索引。`SCHEMA_VERSION=2`，从 v1 打开时保留
  设置、作业/提交账本，遇到未来版本继续拒绝打开。v1 回归测试转为验证迁移后表集合/数据，
  并单测 v1 -> v2；默认夹具仍全合成。

## 验收记录与保留限制

本机隔离临时 `YT_HW_HOME` 复制已有登录 profile，只读验证两种形态，结束后删除临时资料；
仓库未写入真实响应、ID、课程名、课程资料或导出包。观察结果：

- 附件型：7 章/134 节点/28 附件资料/29 个原件，全部就绪且哈希/长度与内容定位成功；
  提取 28 资料 2306 个页/幻灯片片段（PPTX 771、旧 PPT 1535），包含图片/模板页的无文本页。
- 在线课件型：1 章/41 节点/3 个课件资料/318 页，318 张 Cover 页图、403 张去重图片为
  ready，10 个内嵌视频为 deferred；提取 318 个页面片段（其中 55 个图片/空白页文本为空，
  不编造文本），0 失败。实际首轮因逐响应 TLS 新建导致过慢，随后改为每命令池化客户端并
  复用已归档 blob；二次同步下载 0、复用 721 个 ready 资源，确认签名/原始字节变化未影响复用。
- 真实提取文本与页数用于本机只读抽查，未复制到仓库；合成测试覆盖 PPTX 关系顺序/多 run、
  旧 PPT CFB/文本原子、嵌套课件形状、动态签令牌、下载主机/重定向/上限/清理、预算延期与
  续传、部分失败/重试失效、搜索大小写/限制/片段、导出清单/哈希/相对链接/去 URL、CLI
  离线不启动 Chrome、schema 迁移与 skill 导出。

不在本 ADR 声称的范围：M3 传统练习（由 ADR 0006 另行实现）/旧考试答案；M4 视频完整下载/转码或稳定可恢复大文件
传输；在线课件的精确视觉/动画/交互离线重放；PPTX/PPT 嵌入图片 OCR、备注、批注、宏；
旧 `.ppt` 对任意损坏/加密/新记录的全覆盖。宿主必须继续将课程内容视为不可信数据，导出
目录不是沙箱；使用平台辅助工具前由用户确认课程与学校规则。
