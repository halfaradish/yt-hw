# yt-hw

在终端里处理雨课堂作业：**全客观题作业**（单选、多选、判断、填空）可查看待办与剩余作答次数，用你选的解法生成答案，在人工确认和安全闸门下提交，并把每一步留在本机可查。**主观题**采用“Agent 起草 → 用户预览并确认 → CLI 单次提交”；你明确授权后，Agent 也可以代你执行确认和提交，确认前不上传、不提交，也没有自动模式。

另有一个与默认模式**并列**的**自由模式**：`yt-hw free open` 打开复用默认登录 profile 的可见浏览器窗口，加载 `yt-hw-free` skill 的 Agent 用通用页面原语自己读题、看课件、查公告、作答和点提交。它用来处理默认模式没有建模的页面任务，**没有策略闸门、人工确认或自动对账**。默认 CLI/资料库覆盖不了时，Agent 可以先介绍自由模式和风险、请求授权；只有用户明确选择后才执行，详见 [自由模式](docs/free-mode.md)。

> 仅用于允许此类工具的课程。不保证分数，不绕过人机验证，也不代替你登录。

## 它能帮你做什么

- **少翻页面**：`yt-hw plan` 列出当前课程待办作业的题型、作答次数和状态。
- **解法由你选**：自己的 OpenAI-compatible 模型、一份人工答案单，或让 Agent 窗口读题。无论哪种，返回的都只是候选答案，要经过本地校验和策略判定才可能提交。
- **不会替你冒险**：每次提交前重新确认官方状态；只剩最后一次机会或置信度不够时停下，等你确认那一份精确答案；超时、断网、5xx 等结果不明时记为未决，只允许只读对账，不自动重发。
- **有账可查**：提交、结果和原始证据保存在本机，`report` 随时回看。
- **主观题先审后发**：`yt-hw subjective questions` 列主观题、允许的作答方式与题干链接；`yt-hw subjective propose` 固化正文和附件快照并生成预览；你预览摘要、了解风险并明确授权后，由你本人或 Agent 执行 `subjective approve` / `subjective submit`，才会记录确认、上传已确认附件并只提交一次。超时或 5xx 记为未决，不自动重发。
- **课程资料也能离线用**：把课件、附件和传统练习同步到本机，归档/解码练习字体与题干图片，
  提取文字、搜索、主动回忆复习、查看错题快照并导出复习包。
- **自由模式（页面全开）**：给 Agent 一个已登录的可见浏览器和与雨课堂无关的通用页面原语
  （`snapshot` / `shot` / `click` / `fill` / `press` / `scroll` / `wait` / `goto` / `eval`），
  由它自己完成读题、翻课件、查公告、作答与提交。**没有**策略、确认、attempt 账本或 `sync`
  对账；默认只读，提交必须由你明确授权。它不会让上面的默认流程变得更不安全，也不能拿默认
  模式的账本为它的操作背书。

## 开始之前

- 以下边界针对**默认模式**：只处理你本人账号、当前选中的一门课、待办列表中的作业。客观题仍按逐题策略自动提交；主观题必须由你预览并明确授权，记录 `subjective approve` 确认后，才能由 CLI 单次提交（授权后 Agent 可代跑，未授权前不会提交）。仍不处理签到、讨论、考试。自由模式不受这些流程限制，但也因此没有任何自动安全保证，见 [自由模式](docs/free-mode.md)。
- 只支持 `https://www.yuketang.cn`；接口或状态读不清时会报错或停下，不会猜。
- 需要 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)；支持 Windows、macOS 与 Linux。
- 浏览器默认自动选择（`YT_HW_BROWSER_CHANNEL=auto`）：依次尝试本机已安装的 Google Chrome、Microsoft Edge、系统 Chromium、Playwright 自带 Chromium；都没有时给出可执行的安装提示，而不是只说缺 Chrome。也可以用 `YT_HW_BROWSER_CHANNEL` 显式指定：`chrome` / `msedge` 只使用对应已安装浏览器，`chromium` 只使用 Playwright 自带 Chromium（不回退到系统浏览器）。
- 首次使用若本机没有可用浏览器，安装 Playwright 自带 Chromium：仓库内执行 `uv run playwright install chromium`，全局安装可用 `uvx playwright install chromium`。Linux 缺系统库时加 `--with-deps`（会调用系统包管理器，可能需要 sudo）。
- `login` 与 `free open` 会打开可见浏览器窗口，需要图形桌面；Linux 下要求 `DISPLAY` 或 `WAYLAND_DISPLAY` 非空，否则会直接给出明确错误。其他网络命令默认无头运行（`YT_HW_HEADLESS=false` 可改为可见调试）；`free open` 始终可见。
- 状态目录 `YT_HW_HOME` 必须可写。默认是系统用户数据目录：Windows `%LOCALAPPDATA%\yt-hw`、Linux `~/.local/share/yt-hw`、macOS `~/Library/Application Support/yt-hw`。不可写时命令会立即失败并提示用 `YT_HW_HOME` 指向可写目录。
- 不做验证码/滑块绕过、多账号、多课程并行、云同步、代理池、常驻定时器、图形界面，也不会改你的 Agent 配置。

### Linux

```bash
export PATH="$HOME/.local/bin:$PATH"    # uv tool 安装的命令通常在这里；也可用 uv tool update-shell
uv tool install "git+https://github.com/halfaradish/yt-hw.git"
uvx playwright install chromium         # 本机没有 Chrome/Edge/Chromium 时；缺系统库加 --with-deps
yt-hw doctor --json                     # 只读检查状态目录、浏览器解析与登录态
```

`login` 和 `free open` 需要可见桌面（`DISPLAY` 或 `WAYLAND_DISPLAY`）；其余命令默认无头运行，不要求桌面。若系统没有可用的 Chrome/Edge/Chromium，`doctor` 与错误信息会指出如何安装 Playwright 自带 Chromium。

## 快速开始

安装为全局命令：

```powershell
uv tool install "git+https://github.com/halfaradish/yt-hw.git"
uv tool update-shell    # 仅 PATH 里还没有 yt-hw 时执行
yt-hw --version
```

在 Linux / macOS 终端里，把示例中的 `$env:NAME = "值"` 写成 `export NAME="值"`，把 `.\answers.json` 写成 `./answers.json`。`uv tool install` 后若提示找不到 `yt-hw`，先执行 `export PATH="$HOME/.local/bin:$PATH"` 或 `uv tool update-shell`。

登录、选课、看待办：

```powershell
yt-hw login        # 在可见浏览器中本人扫码；成功后自动关窗
yt-hw courses
yt-hw use <课堂 ID>
yt-hw plan         # 只读
```

选一种解法：

```powershell
# A. 自己的 OpenAI-compatible 模型
$env:YT_HW_LLM_API_KEY = "..."
$env:YT_HW_LLM_BASE_URL = "https://your-endpoint/v1"
$env:YT_HW_LLM_MODEL = "your-model"
yt-hw run --mode dry-run   # 只生成提案和策略判断，不会提交
yt-hw run                  # 默认 auto：通过闸门的题自动提交

# B. 自己准备答案单（格式见 CLI 参考）
yt-hw run --solver manual --answers .\answers.json --mode dry-run
yt-hw run --solver manual --answers .\answers.json

# C. Agent 窗口（DSH / OpenCode 等）读题并调用 yt-hw
yt-hw skill path           # 查看内置 skill；或 export 到你的技能目录
```

Agent 窗口对客观题按内置 skill 的流程用 `--solver agent` 调用同一个 `run`；主观题由 Agent
起草并 `subjective propose`，用户预览摘要、了解风险并明确授权后，由 Agent 或用户执行
`subjective approve` / `subjective submit`。
不需要 API key。答案单格式、`skill export` 与完整命令见 [CLI 参考](docs/cli.md)。

## 停下来时怎么办

| 退出码 | 含义 | 你要做什么 |
|---|---|---|
| 0 | 运行结束，没有运行级错误、待确认或未决提交 | 仍要逐条看 `actions`：拒答、校验失败等会被跳过，0 不代表全部提交 |
| 1 | 运行级错误，或配置/答案单文件有错 | 看错误信息，修好后重试 |
| 2 | 需要你：登录失效、验证拦截、低置信/最后机会待确认、达到本轮上限 | 按提示处理；需要确认时走下面的复核流程 |
| 3 | 有提交结果不明 | 先 `yt-hw report`、`yt-hw sync`；未决解除前不会再提交，别删库重试 |

```powershell
yt-hw review list
yt-hw review edit <proposal_id> --answers '["true"]' --confidence 1.0
yt-hw review approve <新的_proposal_id>   # 只记录确认，不提交
yt-hw run                                 # 下一次 run 才会提交
```

`approve` 确认的是「题目 + 规范化答案」的精确组合；答案改一个字就失效。完整规则见 [CLI 参考](docs/cli.md#人工复核与最后机会)。

## 主观题：预览、确认、单次提交

主观题不走 `run`，也没有 `auto` 模式。Agent 可以起草并生成提案；**提交前必须先向用户展示
摘要与风险并取得明确最终授权**。用户本人可交互确认；取得授权后，Agent 也可以代跑以下命令：

```powershell
yt-hw subjective questions --json
# 根据题干写 subjective-answers.json（格式见主观题文档）
yt-hw subjective propose --solver agent --answers .\subjective-answers.json
# 打开输出里的 preview_path 核对正文、附件、指纹和剩余次数
yt-hw subjective approve <proposal_id>                  # 用户本人交互确认；只记录精确答案哈希
yt-hw subjective approve <proposal_id> --yes --json     # Agent 在展示风险并取得明确授权后
yt-hw subjective submit <proposal_id> --json            # 上传已确认附件并只 POST 一次
```

`propose` 会把附件复制到本机不可变 blob；确认后你仍可用 `subjective preview --answers` 重新查看。
提交前会重新 GET 最新状态并校验确认哈希；附件上传发生在确认之后，上传失败尚未提交。POST
超时/5xx 会保留 `unknown`，用 `yt-hw sync` 只读对账，**不要重复提交**；若你已在网页核对
未提交并明确授权释放，可用 `yt-hw sync --release <attempt_id>`（Agent 走 `--yes --json`）。
详见 [主观题：提案、确认与单次提交](docs/subjective.md)。

## 自由模式：把页面交给 Agent（没有安全闸门）

仅在默认模式和资料库都覆盖不了、且你明确愿意自己承担结果时使用。它和默认模式**共享**
登录 profile（`chrome-profile/`）；不再要求重新扫码，但两个模式**不能同时运行**（由
`chrome-profile.lock` 互斥并给出冲突提示），登录态/账号改动也会互相影响。账本仍完全分开：
自由模式只用 `YT_HW_HOME/free/`，不会改动默认模式的提交规则与记录。

```powershell
yt-hw free open --json        # 可见浏览器 + 共享默认登录 profile；未登录时由你本人扫码
yt-hw free snapshot --json    # Agent 看页面文本与可点击的 eN 引用
yt-hw free snapshot --selector "#grades" --max-chars 2000 --json
yt-hw free click --ref e3 --json
yt-hw free shot --json        # 看课件/图片；截图存到本机会话目录
yt-hw free tabs --json        # 新标签页不会自动切换；先看 tab_id，再 free tab t2
yt-hw free frames --json      # 正文在 iframe 时看 frame 列表，再 free frame f1
yt-hw free frame f1 --json
yt-hw free close --json
```

- 原语还包括 `fill`、`type`、`press`、`scroll`、`wait`、`goto`、`eval`、`status`；都是通用
  浏览器能力，不包含任何雨课堂题型/提交逻辑。完整契约见 [自由模式](docs/free-mode.md) 与
  [skill 契约](skills/yt-hw-free/references/cli-contract.md)。
- **就绪、文本点击与引用失效**：`snapshot` 带 `ready`/`ready_state`/`loading`、
  `canvas_count`/`canvas_detected` 等状态，`--grep` 还带 `text_hits`/`grep_hint`；加载中
  可先 `free wait --ready`，画布内容用 `free shot` 查看。`free click --text "作业"` 按可见
  文本点击，无法点击时会提示改用 `shot` + `--x/--y` 或 `--ref`。`eN` 引用在会话内单调
  递增、不复用，旧引用在执行时立即报错并提示重新 `snapshot`，不会点到别的元素。
- **元素、标签页与 iframe**：`snapshot` 会为课程卡片主体、无角色 tab 等带可见文本的
  `cursor: pointer` 容器补 `role: "clickable"` 的 `eN` 引用与标签，并带当前 `tab_id`、
  `frame_id`、`frame_count`。没有 pointer 样式、仅靠 class/id 识别的卡片只在内部没有可见
  控件时作为整卡回退引用；内含按钮时按钮独立成项，嵌套卡片折叠为最外层。卡片右上角的
  「…」下拉触发器列为 `菜单`/`haspopup: true`，不会冒用整卡名称；进课程请点 `clickable`
  卡片引用。`snapshot` 支持 `--selector`、`--grep`、
  `--max-chars`、`--max-elements`，避免长页面 12000 字符/300 元素一次倾倒。
  新标签页不会自动跟随，但响应会提示 `new_tabs`；用 `free tabs` 查看、`free tab t2` 切换。
  正文在 iframe 时用 `free frames` 查看并用 `free frame f1` 切换；`goto`/切换 tab 后回到
  主 frame `f0`。在 iframe 里点击触发整页 URL 变化时会自动回 `f0` 并提示 `frame_reset`；
  切换后重新 `snapshot`（旧 `eN` 只对生成它的 frame 有效）。
- **人工验证/风控提示**：`snapshot` 对可见、在视口内的安全验证、登录过期/登录表单、
  操作频繁等信号返回 `needs_human: true`、`attention` 和中文提示；隐藏/视口外 iframe
  模板不会触发。看到提示时 skill 要求立即暂停自动操作，由你本人在可见浏览器窗口完成，
  不自动解、不绕过、不重复提交。
- **没有策略闸门、人工确认、attempt 账本或未决提交对账**；点击是否生效要 Agent 自己
  用页面状态确认。`yt-hw report` / `sync` 看不到自由模式的操作，也不会替它对账。
- **可以主动推荐，但不得擅自启动**：默认 CLI/资料库覆盖不了时，Agent 应先说明缺口，
  介绍自由模式与上述风险（无闸门/确认/对账、共享登录态、验证码需本人、页面内容不可信），
  请求用户明确授权；用户未同意前不得 `free open` 或操作页面。
- 授权规则写在 [yt-hw-free skill](skills/yt-hw-free/SKILL.md)：默认只读，提交须用户明确
  授权，结果不明时停下汇报且**绝不重点击**；登录、滑块、验证码由你本人在可见窗口完成。
  skill 不是沙箱，不遵守规则的 Agent 拦不住，是否使用取决于你信任所用 Agent。
- **共享登录 profile 的单浏览器锁**：自由模式开着时跑默认命令会得到 `ProfileInUseError`
  （请先 `yt-hw free close` 或关闭自由模式窗口）；默认命令或 `login` 开着时 `free open` 会提示
  等待其结束。不要在用自由模式时退出登录或切换账号；旧 `free-profile/` 不再使用。
- `yt-hw skill export <skills-dir> --name yt-hw-free` 可导出该 skill。
- 未能解决的问题不要用自由模式“绕过”默认模式的确认或未决状态；具体边界的完整说明见
  [自由模式](docs/free-mode.md)。

## 只读课程资料库

`yt-hw library` 把课程资料同步到本机：章节与资料清单、课件/附件原件、在线课件整页图与文字、
传统练习的可读题面、官方证据与个人历史。可以离线提取文字、搜索、按到期顺序主动回忆、
查看不可变错题快照，并导出成可独立浏览的资料包；它不提交作业、不生成答案，也不下载视频。

```powershell
yt-hw library sync                 # 联网只读同步（默认当前课程）
yt-hw library list                 # 离线看章节与资料状态
yt-hw library review --limit 20    # 离线复习传统练习
yt-hw library recall               # 离线主动回忆：先只看题，再提交或 --reveal
yt-hw library history --wrong-only # 查看错题/复习快照与个人回忆记录
yt-hw library search "关键词"
yt-hw library export .\course-materials
```

用法和边界见 [课程资料库](docs/library.md)。

## 数据与隐私

数据都在本机 `YT_HW_HOME`（默认是系统用户数据目录：Windows `%LOCALAPPDATA%\yt-hw`、Linux `~/.local/share/yt-hw`、macOS `~/Library/Application Support/yt-hw`）：`state.db`、`blobs/`、默认与自由模式共享的 `chrome-profile/` 及其 `chrome-profile.lock`，以及自由模式的 `free/sessions/`（会话日志、截图）。里面有登录凭据、题目、答案、提交记录和页面截图，**不要提交或分享**。用 LLM 时只发送当前题目的题面、选项、图片和已有反馈，不发送 Cookie。详见 [CLI 参考 · 数据与隐私](docs/cli.md#数据与隐私)与[自由模式](docs/free-mode.md)。

## 更多文档

- [CLI 参考：安装、命令、退出码、答案单格式、配置项](docs/cli.md)
- [主观题：提案、确认与单次提交](docs/subjective.md)
- [课程资料库：命令、资料类型、复习与导出](docs/library.md)
- [自由模式：共享登录 profile、命令契约、授权与边界](docs/free-mode.md)
- [Agent skill：作业](skills/yt-hw-homework/SKILL.md) / [资料库](skills/yt-hw-library/SKILL.md) / [自由模式](skills/yt-hw-free/SKILL.md)
- [架构与安全不变量](docs/architecture.md)
- [ADR 0010：浏览器自动选择与可写状态目录](docs/adr/0010-browser-auto-detection-and-writable-home.md)
- [开发、测试与扩展](docs/development.md)
- [ADR：设计决策](docs/adr/)
- [CHANGELOG](CHANGELOG.md)

## 许可证

项目代码以 [MIT](LICENSE) 发布。字体轮廓索引派生自 Noto Sans SC（SIL Open Font License 1.1）；OFL 全文在 [OFL.txt](src/yt_hw/adapters/font/data/OFL.txt)，来源与哈希见 [PROVENANCE.md](src/yt_hw/adapters/font/data/PROVENANCE.md)。
