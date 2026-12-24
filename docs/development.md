# 开发与测试

## 环境

- Python 3.12 或 3.13（开发机为 3.13）
- [uv](https://docs.astral.sh/uv/)
- Google Chrome，或把 `YT_HW_BROWSER_CHANNEL` 设置为实际已安装的 Playwright channel
  （例如 `msedge`）

```powershell
uv sync --locked
uv run yt-hw --help
```

默认测试不访问网络、不打开浏览器、不需要真实账号。`live` marker 留给本地只读探测；
默认 `pytest` 配置排除了它。

## 检查命令

```powershell
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest
uv run lint-imports
```

可选的构建检查：

```powershell
uv build
uv run python -c "import zipfile,pathlib; z=zipfile.ZipFile(next(pathlib.Path('dist').glob('*.whl'))); print([n for n in z.namelist() if 'skills/yt-hw-homework/' in n])"
```

## 目录

```text
src/yt_hw/
  config.py                环境变量读取与部署 host 校验
  domain/                  值对象、规则；不得 import 任何 I/O
    model/                 Pydantic v2 冻结值对象
    rules/                 answer_format / policy / outcome / fingerprint
  application/
    ports/                 BlobStore / StateStore / YuketangGateway / AnswerSolver / Clock / Sleeper
    usecases/              course / planning / ingest / questions / propose / review / submit / reconcile / run / report
    results.py             CLI/JSON 边界 DTO
  adapters/
    font/                  Noto 轮廓索引 + 密文字体解码
    yuketang/              BrowserSession、HTML/JSON normalize、payload、YuketangClient
    storage/               FileBlobStore、SqliteStateStore、迁移与触发器
    solver/                ManualSolver、AgentAnswerSolver、OpenAICompatibleSolver
    skill_bundle.py        定位随包分发的 skill、导出到 Agent skills 目录
    system/ http.py        时钟/睡眠、公开资源下载
  prompts/solve_v1.md       LLM 系统提示（版本化）
  bootstrap.py             组合根（唯一连接各层的地方）
  interfaces/cli/main.py   Typer CLI
tests/
  factories.py, fakes.py   合成数据/内存网关/求解器
  contract/                normalize 与 client 契约，全部合成数据
  unit/                    domain、存储、字体、求解器、用案例、CLI
  fixtures/fonts/          OFL 来源的 10 个字形小字体（密文轮换）
scripts/build_outline_index.py
skills/yt-hw-homework/    主控 Agent 的 skill（SKILL.md + references/cli-contract.md）
```

## 修改时的约定

- 领域规则先用纯函数测试；不要在 adapter 里再实现一套策略。
- 任何新增提交路径都必须复用 `SubmitAttemptService` 的
  prepared -> POST -> GET 流程，不得在 adapter 内重试 POST。
- 迁移只向 `PRAGMA user_version` 递增；不要改写已发布迁移。只追加表由触发器保护。
- 所有测试数据用 `tests/factories.py` / `tests/fakes.py` 造合成 ID（`p-1001`、
  `900001` 等）。**不要把真实课堂/学校 ID、Cookie、Chrome profile、原始作答或平台
  返回的字体复制进仓库。**
- 新的发布字段或外部依赖要同步更新 `pyproject.toml`、`uv.lock`、本文件与 CHANGELOG。
- CLI 面向用户的说明保持中文；JSON 键、枚举值、事件名保持英文。
- `questions --json`、`--solver agent` 的字段、错误语义与 `skills/yt-hw-homework/`
  中的契约参考必须同步更新；修改 skill 时不要引入新的提交路径或任务存储。
- skill 的唯一源码在 `skills/yt-hw-homework/`。`pyproject.toml` 的 wheel
  `force-include` 把它打包到 `yt_hw/skills/yt-hw-homework/`，sdist 也包含
  `skills/`；`skill_bundle.py` 优先读安装包内副本（源码运行回退到仓库目录）。
  因此 wheel 安装的用户可用 `yt-hw skill path` / `yt-hw skill export <skills-dir>`
  获取 skill，不必依赖仓库；改 skill 后务必检查 wheel 内容。导出绝不覆盖已有目录，
  也不自动改 Agent 配置。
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

- `state.db`（SQLite，WAL 文件也在）：状态、提案、确认、尝试、结果、events
- `blobs/`：内容寻址的作业原文、字体、图片与提交响应
- `chrome-profile/`：专用浏览器 profile（含登录 Cookie）

这些都属于个人敏感数据，`.gitignore` 只做最低限度防误提交；发布前务必检查
`git status`，不要 `git add -f` 任何本地数据。

## 常见问题

- **Chrome 启动失败**：确认已安装 Chrome，或用 `YT_HW_BROWSER_CHANNEL=msedge` 选择
  Playwright 支持的浏览器 channel。产品不会自动下载/安装浏览器。
- **doctor 登录无效**：运行 `yt-hw login`，本人在可见窗口扫码/完成验证后再试。
  工具不会绕过安全验证。
- **run 退出 3**：存在 `unknown` 尝试。先 `yt-hw report --json` 和 `yt-hw sync`，
  核对平台页面；在未决状态清掉前不会再发新提交。绝不通过删除数据库重试。
- **字体解码失败**：确认作业字体来自平台当前响应，重新 `yt-hw ingest --leaf ...`；
  索引缺字或平台换字体会带着错误停下，不提交该作业。
