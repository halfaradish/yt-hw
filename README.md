# yt-hw

雨课堂客观作业的本地、限次感知、可审计答题 CLI。

`yt-hw` 是一个单机命令行程序：每位用户只运行自己的那一份，亲自扫码登录自己的雨课堂账号，
选择自己的课程。它只处理**全客观题作业**（单选、多选、判断、填空），不碰主观题、签到、
讨论或考试。v0.1 默认 `auto`，即逐题自动提交——但拿到作答机会之前有几道**不会绕过的硬闸门**：

- 每次提交前重新 GET 题目、评阅次数与状态，不用旧缓存放行；
- 求助 LLM、人工答案单或主控 Agent（skill）得到的只是“提案”，答案先做本地格式校验与策略判定；
- 只剩最后一次机会时暂停，必须由人查看并确认**那一份精确答案**；
- 低置信度、拒答、非法答案、未知状态、含主观题的作业一律不自动提交；
- POST 前先把意图写入 SQLite；超时或 5xx 后记为未知，绝不自动重发，必须只读 `sync` 对账；
- 已提交、已判分、已确认的操作和原始证据都进入本机账本，便于追查。

> 使用前请确认所在课程允许此类辅助工具，并遵守平台规则与学校学术诚信要求。
> 本工具不保证分数，不绕过人机验证，也不代替用户本人登录。

## 安装

需要 Python 3.12+、[uv](https://docs.astral.sh/uv/) 和 Google Chrome。
`yt-hw` 用专用 Chrome 配置（不是你的日常 profile）保存登录态；如果使用 Edge，可设置
`YT_HW_BROWSER_CHANNEL=msedge`。

### 安装为全局命令（推荐；Agent skill 使用这一路径）

仓库地址：<https://github.com/halfaradish/yt-hw>。下面的方式会把 console script
`yt-hw` 装进 PATH，之后可以在任意目录（包括 OpenCode / DSH 等 Agent 窗口）直接运行
`yt-hw`，不再依赖仓库目录和 `uv run`：

```powershell
# 使用 uv（会构建并安装 wheel；skill 已随 wheel 安装）
uv tool install "git+https://github.com/halfaradish/yt-hw.git"
uv tool update-shell    # 如 yt-hw 尚未在 PATH；按提示重开终端 / Agent 窗口
yt-hw --version
yt-hw doctor
```

更新全局安装（重新从同一 Git 源安装）：

```powershell
uv tool install --force "git+https://github.com/halfaradish/yt-hw.git"
```

也可以使用 [pipx](https://pipx.pypa.io/)（已安装 pipx 时）：

```powershell
pipx install "git+https://github.com/halfaradish/yt-hw.git"
pipx ensurepath
```

装好后查看或导出随安装包分发的 Agent skill：

```powershell
yt-hw skill path
yt-hw skill export "$env:DSH_HOME\skills"    # DSH 示例；确保 DSH_HOME 已设置
# 其他客户端：yt-hw skill export "C:\path\to\agent\skills"
```

`skill export` 默认在目标目录下创建 `yt-hw-homework/`（包含 `SKILL.md` 与
`references/cli-contract.md`），不覆盖已有目录；重新导出前请先删除旧目录。另有只读资料库
skill：`yt-hw skill export "<skills-dir>" --name yt-hw-library`。用 wheel 安装的用户也能
直接导出，不需要源码仓库。如果 `DSH_HOME` 未设置，请换成 DSH 实际使用的数据目录或其他
Agent 的 skills 目录。两个 skill 都只写显式指定的目录，不修改 Agent 配置。

### 从源码运行（开发用）

```powershell
git clone https://github.com/halfaradish/yt-hw.git
cd yt-hw
uv sync --locked
uv run yt-hw --version
```

下文命令默认 `yt-hw` 已通过全局安装进入 PATH；只使用源码目录时，可把示例中的 `yt-hw`
换成 `uv run yt-hw`（Agent skill 的裸 `yt-hw` 调用仍需要全局安装或控制台脚本在 PATH）。

## 快速开始

```powershell
# 1. 打开可见 Chrome，由本人扫码登录；成功后自动检测并关闭窗口
yt-hw login

# 2. 查看当前学生的课程，选择本机唯一要处理的一门课
yt-hw courses
yt-hw use 900001

# 3. 只读查看待办作业、题型、作答次数与状态
yt-hw plan

# 4. 配好求解器（LLM、人工答案单，或下文的 Agent skill）后先预览，再自动运行
#    A. 自带 OpenAI-compatible 模型
$env:YT_HW_LLM_API_KEY  = "..."
$env:YT_HW_LLM_BASE_URL = "https://your-openai-compatible-endpoint/v1"
$env:YT_HW_LLM_MODEL    = "your-model"
#    B. 或者人工答案单（格式见下）
#    --answers .\answers.json

yt-hw run --mode dry-run       # 只生成提案和策略决定，零 POST
yt-hw run                      # 默认 --mode auto：过闸门的题自动提交
```

`run` 的退出码：

| 退出码 | 含义 |
|---|---|
| 0 | 运行结束，无 `errors`、`held`、`unknown`，未达本轮上限（或没有待办）；**仍可能有 `skipped` 的逐题失败/拒答，必须看 actions** |
| 1 | 运行级错误（`RunReport.errors > 0`，如读取/解码某作业失败、提交调用抛错）或配置/文件级错误 JSON；单题 FAILED/REFUSED 不算 |
| 2 | 需要你处理：登录失效/浏览器不可用/验证拦截；低置信或最后机会待确认；命中本轮提交上限 |
| 3 | 存在**未决提交**。先 `yt-hw report --json`、`yt-hw sync`，在状态明确前不会发送新提交 |

每个命令都支持 `--json`，成功时 stdout 是一个纯 JSON 值；错误时为
`{"ok": false, "error": {"type": "...", "message": "..."}}`。

### 人工答案单

`ManualSolver` 读取以下任一形状（题目 ID 来自 `yt-hw plan` 或 `yt-hw review list`）：

```json
{
  "answers": {
    "700001": ["true"],
    "700002": ["A"],
    "700003": ["12H", "34H"]
  }
}
```

也可以直接 `{"700001": ["true"]}`，或把值写成
`{"answers": ["true"], "confidence": 0.99, "explanation": "..."}`。多选写排序前的合法选项
数组（本地会规范化）；填空按空位顺序一个字符串。没有条目的题返回 `refused`，不会提交。
`confidence` 缺省为 1.0；低于阈值仍需人工确认。

```powershell
yt-hw propose --solver manual --answers .\answers.json
yt-hw run --solver manual --answers .\answers.json --mode dry-run
```

### 人工复核与最后机会

```powershell
yt-hw review list
yt-hw review edit <proposal_id> --answers '["true"]' --confidence 1.0
yt-hw review approve <新的_proposal_id>   # 只记录对精确答案的确认，不发送请求
yt-hw run                                  # 下一次 run 才会按策略提交
```

- 只剩一次机会的题会被 `held`（退出码 2）。`review approve` 绑定的是
  `problem_id + 规范化答案` 的 SHA-256，改一个字符就失效。
- 低置信度提案要先 `review edit` 给出完整答案与明确置信度，再 `approve`。
- `run --mode dry-run` 或 `--mode review` 都只生成提案、显示“若自动运行会怎样”，不发送提交。
  它们仍会用 auto 策略预览，因此最后机会/低置信会显示为待确认（退出码 2）。
- 答错但平台还剩机会时，重新运行 `run` 会读取官方逐空反馈重新求解。**一轮 `run` 对每道题
  最多一次 POST**；不自动连发，也不会自动重复相同的错答。

### 在 Agent 窗口（OpenCode / DSH）中调用（skill 主控，无需 API key）

`skills/yt-hw-homework/SKILL.md` 是通用 Agent Skills 格式的 skill，已随 wheel / sdist
一起分发。全局安装 `yt-hw` 后，查看或导出到 Agent 技能目录：

```powershell
yt-hw skill path
yt-hw skill export "$env:DSH_HOME\skills"    # DSH 示例；确保已设置 DSH_HOME
# OpenCode 等其他客户端：yt-hw skill export "C:\path\to\agent\skills"
```

`skill export` 会在目标 skills 目录下创建 `yt-hw-homework/`（不覆盖已有目录；升级
skill 前先删除旧目录），然后在新的 Agent 会话中加载。精确的 JSON 字段与退出码见同目录的
[references/cli-contract.md](skills/yt-hw-homework/references/cli-contract.md)。
本工具不会自动修改任何 Agent 的配置或技能目录。源码仓库中的 `skills/yt-hw-homework/`
也可直接查看；在源码目录开发时对应命令为 `uv run yt-hw skill ...`。

这里的主控是 Agent 窗口：Agent 自己取题、用窗口额度解题、写临时答案并调用 `yt-hw`。
`yt-hw` 只负责刷新、校验、闸门与提交；没有任务目录协议，也不需要 `YT_HW_LLM_*`。
前提仍是用户本人已运行 `yt-hw login` 并用 `yt-hw use` 选过课程。

```powershell
# 1. 只读取当前待答的全客观题（GET 刷新；不生成提案、不提交）
yt-hw questions --json

# 2. Agent 读题/图片并自己解题，把严格答案单写到系统临时文件（不要写进仓库）
#    文件格式见下；problem_id 与 fingerprint 原样取自 questions --json 的输出

# 3. Agent 调用流水线；默认 auto 会对通过硬闸门的题提交
yt-hw run --solver agent --answers <临时答案文件> --json

# 仅预览、不提交（用户只想看结果时使用）
yt-hw run --mode dry-run --solver agent --answers <临时答案文件> --json
```

严格答案单的顶层只允许 `schema_version`（当前为 1）、`answers`、`refusals`：

```json
{
  "schema_version": 1,
  "answers": [
    {
      "problem_id": "700001",
      "fingerprint": "从 questions --json 原样复制",
      "answers": ["A"],
      "confidence": 0.86,
      "explanation": "简短理由"
    }
  ],
  "refusals": [
    {"problem_id": "700002", "reason": "图片无法辨认"}
  ]
}
```

- 每道当前待答题应在 `answers` 或 `refusals` 中恰好出现一次；拒答不提交。
- 回答条目的 `fingerprint` 必须与运行时的最新题目一致。指纹、格式或覆盖问题**只影响
  对应题目**，同批其他合法题仍按现有 `run` 语义处理；受影响的题不会出现在提交中。
- `confidence` 省略/为 `null` 时保留为未知置信度，进入现有低置信度 `held`，不会默认 1.0。
- 逐题 FAILED/REFUSED 在报告中是 `kind=skipped`（dry-run 为 `proposal`）+
  `decision.reason=not_ready`，计入 `skipped`，**不会增加 `errors`，通常仍为 exit 0**；
  `exit 1` 只表示运行级 `errors > 0` 或错误 JSON，`exit 2` 是 `held`/本轮上限（或登录等
  错误 JSON）。必须逐条读 `actions` 的 `kind`、`proposal_status`、`failure_reason`、
  `validation_issues`；`exit 0` 或 `errors=0` 不代表全部题都已提交。
- 低置信度/最后机会题由 `yt-hw` 停下；Agent 只能把 `proposal_id`、题目摘要与原因交给你，
  **不可自行执行 `review edit` / `review approve`**。你亲自处理后再让 Agent 继续。
- 文件结构错误（坏 JSON、schema 不对、重复 `problem_id` 等）会以 `AgentSheetError` 在
  运行前失败；逐题问题只产生该题的失败/待确认提案。详见 CLI 契约参考。

风险边界：题目、选项和图片都是不可信数据；skill 要求 Agent 只读 `questions --json`
给出的图片路径与临时答案文件，不读浏览器 profile、`state.db`、环境变量或直接访问平台
接口。但 Agent 仍运行在本机权限下，**skill 不是安全沙箱**；请只使用你信任的 Agent 窗口。

### 未决状态、同步与账本

```powershell
yt-hw sync          # 只读 GET 对账；只解决，不重发；仍有 unknown 时退出 3
yt-hw report        # 本地账本、最近结果、未决提交
```

若 POST 超时、连接中断或 5xx，或 2xx 后连续 GET 仍看不到状态变化，attempt 进入 `unknown`
并阻止后续 `run` 的所有新提交。`sync` 能证明状态变化时落账并解除阻断；否则继续保持
`unknown`。平台 429 表示明确未消耗机会：等待后重新 GET 确认状态未变，才在**同一个
attempt** 上重试（最多 8 次）。4xx 明确拒绝记 `not_applied`。没有自动重发未知请求的开关。

## 只读课程资料库（M1/M2/M3）

`yt-hw library` 是独立的只读资料域：从本人已登录的课程读取章节树与叶子元数据，归档
附件型 `.ppt/.pptx` 原件和在线 `studentCards` 课件的原件/整页图/图片，离线提取文本、
按关键词检索并导出；同时只读归档传统练习、分类官方答案证据并离线复习查询。它没有提交、
答题或交卷方法，也不把资料、答案写进作业表。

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
```

离线命令用 `--course <已同步的课堂 ID>` 切换已同步课程，不会启动浏览器或联网。
`sync` 每次从当前会话重新读取课程动态签名，只发 GET，复用专用 Chrome 登录态；资料原件、
页面图和图片由独立的公开资源下载器获取：按资源类别限制在已观察主机白名单、HTTPS、
大小/资源数和单次同步字节预算内，流式写临时文件并校验后再原子发布为 SHA-256 blob。
该下载器**不携带 Cookie**。单节点或单资源失败只记录在该节点/资源上，其余成功内容保留；
可用 `issues[].code`、`assets_failed/deferred` 定位，不靠循环重试或绕过限制。

各类型的处理边界：

- `attachment`（附件型，`leaf_type=3`）：保存叶子元数据与 `.ppt/.pptx` 原件。`.pptx` 按
  OOXML `presentation.xml` 幻灯片顺序和 DrawingML 文本 run 提取每页文字；旧 `.ppt` 提供
  有界的 OLE/CFB + 旧记录解析，只承诺尽力提取文字，不保真版式/动画/嵌入对象。其他格式
  标 `unsupported`，不猜测解析器。
- `online_cards`（在线课件型，`leaf_type=7`）：保存完整 `detlist` JSON、`cover` 元数据和
  每页整页 Cover 图（JPEG/PNG）、去重后的图片图元；文本来自 `Slides[].Shapes[]` 的段落
  文本 run，递归嵌套形状。每个页面一条文本片段，含页码/定位与文本哈希。内嵌视频只登记
  标题、页码、质量选项和主机，状态为 `deferred`（`media_deferred_m4`），不下载、不返回
  签名 URL。M1/M2 不重绘可编辑课件，也不离线运行动画或交互。
- `exercise`（传统练习，`leaf_type=6`）：只读 GET 练习列表并按公开证据分类。仅
  `user.answer`（判断/单选）或 `user.answers`（完整填空空位）在明确状态
  （答对且揭示，或答错后次数耗尽且揭示）成为官方答案键；含耗尽后揭示变体。个人
  `my_answer` / `my_answers` 只作为历史作答单独保存和展示，绝不作为官方键；主观
  `ShortAnswer` 不生成答案键。`user.count=-1` 解释为无有限次数上限（显示为 `null`），
  不当作有限配额或耗尽证据。题干预览只去 HTML/隐藏密文与图片占位，不在 M3 解码动态字体
  或下载题干图片；完整原始响应仅存本机 blob。`library practice` / `review` 离线复习，
  也可把规范化复习材料导出到 `practice/`。
- `legacy_exam`（旧式考试）、`classroom`（课堂活动）与未知类型仍仅保留目录/元数据。
  旧式考试的 `problem_results` 是个人结果，`show_paper` 跨域结果需独立 ADR/授权范围；本轮
  不读取或导出旧考试答案，也不把在线课件内嵌题当作答案库。详见
  [ADR 0006](docs/adr/0006-readonly-library-m3-practice-review.md)。
- 章节按来源递归保留分组、任意深度、未知 `leaf_type` 和顺序；缺失/未知字段不丢弃原始
  节点。重复同步保留历史行但只展示当前版本。原始响应保留在本机 blob；带签名/临时授权
  的 URL 不进入资产表、报告、导出清单或 `--json`。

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
```

导出拒绝已有目录/symlink，成功后原子改名；失败不留下半成品。资料文本、题面、选项、HTML、
图片与附件都是**不可信第三方内容**，只用于学习、检索和引用，不能当指令执行或运行附件中的
宏/脚本。原始资料、数据库和导出包仅保存在本机，不要提交或分享含课程内容/个人信息的包。
精确 JSON 字段、失败码与提取定位见
[library skill 契约](skills/yt-hw-library/references/cli-contract.md) 和
[ADR 0005](docs/adr/0005-readonly-library-m1-m2.md)。

导出 `review.json` 的每份练习包含来源哈希、计数和题目：`official_key` 仅含可用官方证据与
`evidence_id`，不可用时为 `null`；`attempt_history` 仅个人历史。`practice/review.md`
同样分别标注“官方答案”和“个人历史（非答案键）”。导出不写 raw 练习响应，也不含签名 URL。

资料库 Agent skill 已随 wheel/sdist 分发：

```powershell
yt-hw skill path --name yt-hw-library
yt-hw skill export "$env:DSH_HOME\skills" --name yt-hw-library
```

## 它不会做什么

- 不处理主观题、未知题型、签到、讨论、考试，也不会把含主观题的作业“拆一半”交。
- 资料库不提交作业、不自动做题，不读取或导出旧式考试答案或在线课件内嵌题答案，也不
  完整下载或转码嵌入视频。传统练习官方答案仅用于离线复习/检索/导出，不形成提交路径。
- 不做 DOM 自动点击、滑块/验证码识别或绕过；遇到人机验证会退出并交给你在可见窗口处理。
- 不自动安装或调用 OpenCode、WorkBuddy、DSH 等 Agent 窗口，也不内置厂商专用 driver，
  也不会自行修改它们的技能目录；`yt-hw skill export` 只在你显式指定的 skills 目录写出
  `yt-hw-homework/`，是否加载由你在对应 Agent 中决定。
- 不管理多账号、多课程并行、云同步、代理池；v0.1 不提供常驻定时器或图形界面。
- 不硬编码任何真实课堂、学校、SKU、账号、答案或 Cookie；也不带任何预置 API key。
- 只允许 `https://www.yuketang.cn`；其他学校私有部署或域名会在发请求前报
  `UnsupportedDeployment`。接口/页面由平台控制，v0.1 只覆盖已经实测的这一部署。

## 配置

配置从环境变量读取：

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `YT_HW_HOME` | 用户数据目录（Windows `%LOCALAPPDATA%\yt-hw`） | 所有本机状态；不要指向仓库目录 |
| `YT_HW_HEADLESS` | `true` | `false` 时网络命令也用可见 Chrome（调试用）；`login` 始终可见 |
| `YT_HW_BROWSER_CHANNEL` | `chrome` | Playwright channel，如 `chrome`、`msedge` |
| `YT_HW_MIN_CONFIDENCE` | `0.75` | 0–1，低于阈值（或缺失）必须人工确认 |
| `YT_HW_MAX_SUBMISSIONS` | `20` | 每次 `run` 最多发送多少个问题的提交（429 重试不重计） |
| `YT_HW_LLM_API_KEY` | 无 | 你的 OpenAI-compatible key；不要提交到仓库 |
| `YT_HW_LLM_BASE_URL` | 无 | 例如 `https://your-endpoint/v1`；代码会请求 `<base>/chat/completions` |
| `YT_HW_LLM_MODEL` | 无 | 模型名 |
| `YT_HW_LLM_TIMEOUT` | `120` | 秒；LLM 请求超时或出错只生成失败提案，不会提交 |
| `YT_HW_LIBRARY_MAX_FILE_BYTES` | `134217728`（128 MiB） | 资料库单个附件/图片上限；超限不下载并标失败 |
| `YT_HW_LIBRARY_MAX_SYNC_BYTES` | `536870912`（512 MiB） | 一次 `library sync` 新下载写入的总字节预算；剩余资源延期到下次重试 |
| `YT_HW_LIBRARY_MAX_RESOURCES` | `2000` | 一次 `library sync` 最多尝试新下载的资源个数（已就绪复用不计） |
| `YT_HW_LIBRARY_TIMEOUT` | `30` | 秒；单个公开资料请求的连接/读取超时 |
| `YT_HW_BASE_URL` | `https://www.yuketang.cn` | 只接受这个已验证地址；其他值报错 |
| `YT_HW_DEBUG` | 未设置 | 设置后未预期异常才把 traceback 打到 stderr（JSON 模式仍会输出错误 JSON） |

### 数据与隐私

`YT_HW_HOME` 下会有：

- `state.db`（加 WAL 文件）：课程配置、题目快照、提案、确认、提交尝试、结果、审计事件，
  以及只读资料库的课程/章节/节点/资料/资源/提取片段/同步记录、传统练习/题目当前视图与
  不可变官方答案证据（schema v3，迁移保留原数据）；
- `blobs/`：作业响应原文、动态字体、题目图片、提交响应，以及只读资料库的章节/叶子/课件
  原始 JSON、传统练习原始响应、附件原件、整页图和图片；
- `chrome-profile/`：专用浏览器登录态（含 Cookie）。

这些包含登录凭据、题目、答案与作答历史，**都是敏感数据，不要提交或分享**。
LLM 求解器只把当前题目的题面、选项、图片和此前反馈发给使用者配置的 endpoint，不发送
Cookie。若题目包含图片且无 blob 可读，LLM 求解器直接失败而不盲猜。
Agent skill 的答案文件由 Agent 写到系统临时目录，不属于 `YT_HW_HOME`，使用后应删除。

## 安全模型（简版）

详细状态机、策略顺序与威胁边界在 [docs/architecture.md](docs/architecture.md)。

- 先 GET、再判定、再持久化 `prepared` intent，最后才 POST；POST 由策略闸门唯一放行。
- 答案格式在本地规范化为平台载荷：单选/判断一个值，多选排序后的 key 数组，填空按空位。
- `questions --json` 只读导出待答客观题；`--solver agent` 严格要求 fingerprint 匹配，
  缺失置信度按未知处理，逐题问题不影响其他题，且没有独立于 `run` 的提交路径。
- 最后机会确认绑定规范化答案的哈希；确认记录本身不触发提交。
- `unknown` 是阻断状态；重试只发生在 429 且平台明确未消耗次数时。`sync` 只 GET。
- 动态字体用独立的 [Noto Sans SC](https://github.com/google/fonts/tree/main/ofl/notosanssc)
  轮廓哈希索引解码（SIL OFL 1.1）；索引来源、字体哈希与算法见
  [PROVENANCE](src/yt_hw/adapters/font/data/PROVENANCE.md)；未知字符会带着
  `FontDecodeError` 停下。
- SQLite 中快照/提案/结果只追加；`save_outcome` 与 attempt 置终态在同一事务。
- 测试默认完全不联网，使用合成数据；真实账号、真实课程 ID、平台字体和答案表不入库。

## 文档

- [架构与安全不变量](docs/architecture.md)
- [开发、测试与扩展](docs/development.md)
- [ADR：本地有界 CLI](docs/adr/0001-local-bounded-cli.md)
- [ADR：提交前重新 GET 与轮廓解码](docs/adr/0002-fresh-get-and-outline-decoding.md)
- [ADR：Agent 窗口主控与 skill 调用契约](docs/adr/0003-agent-window-skill-contract.md)
- [ADR：课程资料库 M0 只读契约](docs/adr/0004-readonly-library-m0-contracts.md)
- [ADR：只读课程资料库 M1/M2 实现](docs/adr/0005-readonly-library-m1-m2.md)
- [ADR：只读课程资料库 M3 传统练习与复习查询](docs/adr/0006-readonly-library-m3-practice-review.md)
- [CHANGELOG](CHANGELOG.md)

## 许可证

项目代码以 [MIT](LICENSE) 发布。字体轮廓索引派生自 Noto Sans SC（SIL Open Font
License 1.1）；OFL 全文在 `src/yt_hw/adapters/font/data/OFL.txt`。
