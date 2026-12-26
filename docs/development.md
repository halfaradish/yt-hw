# 开发与测试

## 环境

- Python 3.12 或 3.13（开发机为 3.13）
- [uv](https://docs.astral.sh/uv/)
- 浏览器：默认 `YT_HW_BROWSER_CHANNEL=auto`，依次尝试已安装的 Chrome、Edge、系统 Chromium
  与 Playwright 自带 Chromium；也可以显式指定 `chrome`、`msedge`、`chromium`。默认测试不需要
  外网；Playwright 自带 Chromium 可用时真实浏览器测试会随默认 `pytest` 运行（只访问本机
  `127.0.0.1` 夹具），不可用时会干净地 skip（见下文“真实浏览器测试与 Linux 冒烟”）。
- Linux 下 `login`、`free open` 与需要可见窗口的真实浏览器测试要求图形桌面（`DISPLAY` 或
  `WAYLAND_DISPLAY`）；无桌面环境可用 `xvfb-run -a` 包一层。

面向使用者的全局安装（`uv tool` / `pipx`）和升级见
[CLI 参考](cli.md#安装与升级)；本节只说明源码开发环境。用户使用说明在
[README](../README.md)，全部命令见 [CLI 参考](cli.md)，资料库见
[课程资料库](library.md)。

```powershell
uv sync --locked
uv run yt-hw --help
```

默认测试不访问外网、不需要真实账号；Playwright 自带 Chromium 不可用时也不打开浏览器并
skip 相关测试。`live` marker 留给本地只读探测；默认 `pytest` 配置排除了它。

## 检查命令

```powershell
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest
uv run lint-imports
```

CI（`.github/workflows/ci.yml`）在 `ubuntu-latest`、`windows-latest`、`macos-latest` 上分别用
Python 3.12 与 3.13 运行以上五项检查；另有 Linux 真实浏览器 job 安装 Playwright Chromium 并在
`xvfb-run` 下运行真实浏览器测试与 `scripts/linux-smoke.sh`。

## 真实浏览器测试与 Linux 冒烟

真实浏览器测试不需要真实账号或雨课堂网络：它们用 `127.0.0.1` 上的本地夹具页面和临时
`YT_HW_HOME`。Chromium 无法启动时这些测试会干净地 skip，所以默认 `pytest` 仍可离线通过。

```bash
uv sync --locked
uv run playwright install chromium     # Linux 缺系统库时：--with-deps（可能需要 sudo）
bash scripts/linux-smoke.sh            # 本地离线冒烟；无桌面时用 xvfb-run -a 包一层
```

`scripts/linux-smoke.sh` 只使用临时目录与 `127.0.0.1` 本地夹具，不访问雨课堂、不使用真实账号
或已有登录态，并在结束时清理临时目录。它检查：`doctor --json` 的结构化报告、只读/不可写
状态目录的失败提示、默认 `auto` 浏览器解析与 Playwright Chromium，以及对本地夹具页面的自由
模式 snapshot 原语（直接驱动 driver/operations，不经过 `free open`，因此不加载平台页面）。

真实浏览器测试位于 `tests/integration/`（夹具站点与 `test_linux_browser_fixtures.py` 等）；
`tests/integration/` 里的无浏览器检查也随默认 `pytest` 运行。CI 的 Linux 真实浏览器 job 执行
`uv run playwright install --with-deps chromium` 后，用 `xvfb-run -a` 运行 `bash
scripts/linux-smoke.sh` 与 `uv run pytest`。

可选的构建检查：

```powershell
uv build
uv run python -c "import zipfile,pathlib; z=zipfile.ZipFile(next(pathlib.Path('dist').glob('*.whl'))); print([n for n in z.namelist() if '/skills/yt-hw-' in n])"
```

## 目录

```text
src/yt_hw/
  config.py                环境变量读取与部署 host 校验
  domain/                  值对象、规则；不得 import 任何 I/O
    model/                 Pydantic v2 冻结值对象
    rules/                 answer_format / policy / outcome / fingerprint / library 白名单与提取版本
  application/
    ports/                 BlobStore / StateStore / YuketangGateway / AnswerSolver / Clock / Sleeper
                           library: 只读 LibraryGateway / LibraryStore / ResourceFetcher / ContentExtractor
    usecases/              course / planning / ingest / questions / propose / review / submit / reconcile / run / report
                           library (同步、目录、传统练习分类/资源解码/复习、主动回忆/快照、离线提取/检索/导出)
    results.py             CLI/JSON 边界 DTO
  adapters/
    browser_env.py          浏览器 channel/可执行文件解析、桌面检查与状态目录可写探测
    font/                  Noto 轮廓索引 + 密文字体解码
    yuketang/              BrowserSession、normalize、YuketangClient；只读 LibraryGateway/懒加载包装/资料解析
    storage/               FileBlobStore（流式写入）、SqliteStateStore、SqliteLibraryStore、迁移与触发器
    solver/                ManualSolver、AgentAnswerSolver、OpenAICompatibleSolver
    library_download.py    无 Cookie 公开资源流式 GET（角色主机白名单/重定向/预算/哈希）
    library_extract.py     OOXML PPTX、旧 CFB/PPT 记录与在线课件 JSON 文本提取
    library_exercise.py    传统练习官方字段/状态分类、证据/历史规范化与字体/图片资源计划（纯离线解析）
    skill_bundle.py        定位随包分发的 skill、导出到 Agent skills 目录
    system/ http.py        时钟/睡眠、公开资源下载
  prompts/solve_v1.md       LLM 系统提示（版本化）
  bootstrap.py             组合根（唯一连接各层的地方）
  interfaces/cli/main.py   Typer CLI
tests/
  factories.py, fakes.py   合成数据/内存网关/求解器
  integration/             本地 HTTP 夹具与真实浏览器测试（Chromium 不可用时 skip）
  library_samples.py       合成 PPTX/OLE 流构造器（不含真实课件）
  library_exercise_samples.py 合成传统练习响应（官方答案/个人尝试/可解码字体与 URL 哨兵）
  contract/                normalize 与 client 契约，全部合成数据
  unit/                    domain、存储、字体、求解器、用案例、CLI
  fixtures/fonts/          OFL 来源的 10 个字形小字体（密文轮换）
scripts/build_outline_index.py
scripts/linux-smoke.sh      Linux 离线冒烟（临时 home、doctor、只读 home、浏览器、snapshot 夹具）
.github/workflows/ci.yml   平台矩阵检查 + Linux Playwright Chromium 真实浏览器 job
skills/yt-hw-homework/    主控 Agent 的作业 skill（SKILL.md + references/cli-contract.md）
skills/yt-hw-library/     只读资料库 skill（同步→复习/提取/检索/导出，不提交作业）
```

## 修改时的约定

- 领域规则先用纯函数测试；不要在 adapter 里再实现一套策略。
- 任何新增提交路径都必须复用 `SubmitAttemptService` 的
  prepared -> POST -> GET 流程，不得在 adapter 内重试 POST。
- 迁移只向 `PRAGMA user_version` 递增；不要改写已发布迁移。官方证据、练习观察快照与回忆
  尝试只追加并由触发器保护；schema v4 的当前练习表可替换但旧快照必须可读。
- 所有测试数据用 `tests/factories.py` / `tests/fakes.py` 造合成 ID（`p-1001`、
  `900001` 等）。**不要把真实课堂/学校 ID、Cookie、Chrome profile、原始作答或平台
  返回的字体复制进仓库。**
- 新的发布字段或外部依赖要同步更新 `pyproject.toml`、`uv.lock`、本文件与 CHANGELOG。
- CLI 面向用户的说明保持中文；JSON 键、枚举值、事件名保持英文。
- 浏览器与状态目录的诊断放在 `adapters/browser_env.py`：它只向 `bootstrap` / `interfaces` 提供
  浏览器解析、桌面检查和状态目录可写探测；`domain` 与 `application` 不得 import 它。`doctor`
  的 DTO 仍在 `application/results.py`，由 `bootstrap` 组装；不得把浏览器选择逻辑下放到
  领域规则或直接写进自由模式 driver。新的 `doctor` 字段必须同步本文件、`docs/cli.md` 与
  `tests/`。
- `questions --json`、`--solver agent` 的字段、错误语义与 `skills/yt-hw-homework/`
  中的契约参考必须同步更新；修改 skill 时不要引入新的提交路径或任务存储。
- skill 的唯一源码在 `skills/yt-hw-homework/`、`skills/yt-hw-library/` 与
  `skills/yt-hw-free/`。`skills/yt-hw-free/references/cli-contract.md` 描述 `yt-hw free`
  已实现的信封/字段/限制；改自由模式 CLI 或 driver 时同步该契约、`docs/free-mode.md` 与
  `docs/architecture.md` §10。自由模式是独立页面执行面：`adapters/free` 与
  `interfaces/cli/free.py` 不得 import `yt_hw.application` 或 `yt_hw.domain.rules.policy`
  （import-linter forbidden contract 强制）；它没有策略、确认、attempt 账本或自动对账，
  不要为了复用流程把默认模式的安全不变量接回来或写进 `state.db`。真实会话/浏览器测试用
   临时 `YT_HW_HOME`，结束后删除；默认测试只允许本机浏览器 + `page.route`/loopback 夹具，
  不访问真实平台。
  默认与自由模式共享 `chrome-profile`，由 `yt_hw.adapters.profile_lock` 的
  `chrome-profile.lock` 保证同一时刻只有一个 `BrowserSession`：新增任何启动 Chromium
  persistent context 的路径都必须经过 `BrowserSession.start()`（它负责加锁/释放），不要
  绕过锁直接 `launch_persistent_context`。锁冲突文案的契约与测试见 ADR 0009、
  `tests/unit/test_profile_lock.py` 与 `tests/unit/test_browser_session_lock.py`。
  `pyproject.toml` 的 wheel `force-include` 分别打包到 `yt_hw/skills/<name>/`，sdist 也包含
  `skills/`；`skill_bundle.py` 优先读安装包内副本（源码运行回退到仓库目录）。
  因此 wheel 安装的用户可用 `yt-hw skill path [--name <name>]` /
  `yt-hw skill export <skills-dir> [--name <name>]` 获取 skill，不必依赖仓库；默认
  `--name` 仍为 `yt-hw-homework`。改 skill 后务必检查 wheel 内容。导出绝不覆盖已有
  目录，也不自动改 Agent 配置。
- 资料库是独立只读用例域：`LibraryGateway` 只能读，不得复用或暴露作业提交方法；新增
  资源类别须先在 `domain/rules/library.py` 显式列出白名单和预算。离线命令通过
  `LazyLibraryGateway` 保证不实例化浏览器。提取器版本变化要同步 bump
  `LIBRARY_DOCUMENT_VERSION`（资料文本）或 `LIBRARY_EXERCISE_VERSION`（传统练习复习）并更新
  `skills/yt-hw-library/references/cli-contract.md`；个人 `my_answer(s)` 永不传给官方键
  分类纯函数，官方证据/练习快照/回忆尝试表只追加，其 UPDATE/DELETE 由触发器拒绝；
  资料与练习字体/图片共享下载预算，练习资源角色白名单只从内存 URL 计划进入下载器，源 URL
  不得进入领域模型、JSON、SQLite 或导出。主动回忆只写 `library_recall_attempts`，不能导入
  作业提交用例或产生平台写请求。
  新增或修改官方状态/题型规则时先补纯函数矩阵与合成响应规范化测试；
  不要把签名 URL、真实课程 ID 或原始响应放进夹具/清单/测试快照。
- 真实浏览器探测用临时 `YT_HW_HOME` 和本机已有的登录态副本；结束即删，不写入仓库，
  也不要把原始响应贴进 issue/日志。

## 字体索引重建

```powershell
# 从 https://github.com/google/fonts/tree/main/ofl/notosanssc 获取
# NotoSansSC[wght].ttf 与 OFL.txt，确认字体来源与哈希见
# src/yt_hw/adapters/font/data/PROVENANCE.md
uv run python scripts/build_outline_index.py --font .\NotoSansSC[wght].ttf
```

索引文件与 OFL 随 wheel 打包；运行时不需要系统字体，也不访问网络取参考字体。

## 本地数据

默认 `YT_HW_HOME` 使用 platformdirs 的用户数据目录（Windows 为
`%LOCALAPPDATA%\yt-hw`）。其中：

- `state.db`（SQLite，WAL 文件也在）：状态、提案、确认、尝试、结果、events；以及
   `library_*` 章节/资料/资源/派生文本/同步记录、传统练习当前视图与不可变官方答案证据、
   schema v4 练习字体/图片资源、练习观察快照和主动回忆尝试
- `blobs/`：内容寻址的作业原文、字体、图片与提交响应；资料库原始响应、传统练习响应、
  练习字体与题干图片、课件原件、整页图/图片
- `chrome-profile/`：默认与自由模式共享的浏览器 profile（含登录 Cookie）
- `chrome-profile.lock`：共享 profile 的跨进程锁（PID、owner、free 会话 ID、时间、随机 token）
- `free/`：自由模式状态指针、broker 日志、会话 journal 与截图（默认模式不读取）

这些都属于个人敏感数据，`.gitignore` 只做最低限度防误提交；发布前务必检查
`git status`，不要 `git add -f` 任何本地数据。

## 常见问题

- **找不到可用浏览器 / 浏览器启动失败**：先跑 `yt-hw doctor --json`，看
  `browser_channel_requested`、`browser_channel_resolved`、`browser_executable` 与
  `playwright_chromium_available`。默认 `auto` 会依次尝试已安装的 Chrome、Edge、系统
  Chromium 与 Playwright 自带 Chromium；若都没有，执行 `uvx playwright install chromium`
  （Linux 缺系统库时加 `--with-deps`），或用 `YT_HW_BROWSER_CHANNEL` 显式指定已安装的
  `chrome`、`msedge`、`chromium`。产品不会静默下载/安装浏览器。
- **`login` / `free open` 提示需要可见桌面**：Linux 下确认 `DISPLAY` 或 `WAYLAND_DISPLAY`
  非空；SSH/容器里可改用本机桌面会话运行，或用 `xvfb-run -a` 跑测试/冒烟。默认模式的
  其他网络命令默认无头，不要求桌面。
- **`YT_HW_HOME` 不可写**：默认状态目录位于系统用户数据目录；容器、只读挂载或受限权限下
  设置可写的 `YT_HW_HOME`（不要指向仓库目录）。不可写时命令会在写入前失败并指向
  `YT_HW_HOME`；`doctor --json` 会返回结构化报告而不是模糊报错。
- **doctor 登录无效**：运行 `yt-hw login`，本人在可见窗口扫码/完成验证后再试。
  工具不会绕过安全验证。
- **run 退出 3**：存在 `unknown` 尝试。先 `yt-hw report --json` 和 `yt-hw sync`，
  核对平台页面；在未决状态清掉前不会再发新提交。绝不通过删除数据库重试。
- **字体解码失败**：确认作业字体来自平台当前响应，重新 `yt-hw ingest --leaf ...`；
  索引缺字或平台换字体会带着错误停下，不提交该作业。
