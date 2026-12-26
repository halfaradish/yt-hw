# ADR 0010：浏览器自动选择、可见桌面前置检查与状态目录可写性 fail-fast

- 状态：已采纳并实现
- 日期：2026-12-27
- 关联：[架构 §2/§10](../architecture.md)、[CLI 参考](../cli.md#环境检查doctor)、[自由模式说明](../free-mode.md)、[开发与测试](../development.md)

## 背景

1. **浏览器入口被写死为 Chrome。** `YT_HW_BROWSER_CHANNEL` 的默认值是 `chrome`，错误信息也
   默认用户没装 Google Chrome。只用 Edge、系统 Chromium 或 Playwright 自带 Chromium 的机器
   因此无法直接使用默认模式和自由模式，即使机器上已经有可用的 Chromium 系浏览器。
2. **可见浏览器缺少前置检查。** `login` 与 `free open` 必须打开可见窗口；Linux 服务器、
   容器或 `ssh` 会话里没有 `DISPLAY`/`WAYLAND_DISPLAY` 时，Playwright 抛出的底层错误既不
   友好，也难以让用户知道该换到图形桌面还是改无头设置。默认模式下 `login` 失败在前置检查
   之前，用户只能看到浏览器启动异常。
3. **状态目录不可写时错误来得太晚。** 旧流程在 `build_context` 里直接 `mkdir` 状态目录，
   不可写时抛出原始 `OSError`（或写入 SQLite 时才失败）。默认状态目录在 Linux/macOS 是
   用户数据目录，在只读 home、容器或 root 拥有的挂载上很容易不可写；用户需要知道
   `YT_HW_HOME` 可以改到可写目录，而不是去猜错误来自数据库还是浏览器。
4. **`doctor` 诊断不透明。** 旧报告只有 `home`、SQLite、浏览器/登录态开关和课程计数。用户
   看不出请求了哪个浏览器通道、实际解析到哪个可执行文件、Playwright 自带 Chromium 是否
   存在、当前 `DISPLAY`/`WAYLAND_DISPLAY` 是什么、profile 锁是否被占用，也不知道状态目录
   到底可不可写。状态目录不可写时 `doctor` 还会在构造上下文阶段直接失败，拿不到任何结构化
   报告。

## 决策

1. **新增 `adapters/browser_env.py` 承载浏览器环境解析。** 模块提供纯函数
   `resolve_browser(requested, ...)`、`inspect_browser_environment(...)`、图形显示检查
   `ensure_headed_display()`，以及目录/路径探测；`bootstrap` 组合这些结果，`interfaces`
   负责渲染，`domain`/`application` 不导入平台适配器（保持 import-linter 方向）。
2. **`YT_HW_BROWSER_CHANNEL` 可取 `auto`（默认）、`chrome`、`msedge`、`chromium`。**
   无效值在加载配置时直接 `ConfigError`，列出允许值。
   - `auto` 按固定顺序解析：已安装的 Google Chrome（`channel="chrome"`）→ 已安装的
     Microsoft Edge（`channel="msedge"`）→ 系统 Chromium（标准安装路径，用
     `executable_path` 启动）→ Playwright 自带 Chromium（不传 channel，无头时使用自带
     headless shell）。
   - `chrome` / `msedge`：只使用对应已安装浏览器，不回退。
   - `chromium`：只使用 Playwright 自带 Chromium（不传 channel），不会选系统 Chromium，
     也不会选系统 Chrome。这样 CI 和需要确定性复现的用户可以明确测自带 Chromium。
3. **不自动下载或安装浏览器。** 解析失败时一次性给出已检查的浏览器来源，并给出可执行的
   安装提示（`uv run playwright install chromium` / `uvx playwright install chromium`，以及
   `--with-deps` 说明）；显式 `chromium` 缺失时只提示安装自带 Chromium，并说明想用系统
   浏览器时改设 `auto`/`chrome`/`msedge`。`chromium` 的语义只覆盖 Playwright 自带包；
   用户自定义路径的系统 Chromium 不在自动探测范围时，应安装自带 Chromium（或使用标准路径）。
4. **可见桌面在启动浏览器前检查。** Linux 下若 `ensure_headed_display` 发现
   `DISPLAY` 与 `WAYLAND_DISPLAY` 均为空，抛 `SessionUnavailable`（退出码 2），提示在图形
   桌面会话中运行 `login`/`free open`，或仅无头访问时设 `YT_HW_HEADLESS=true`。`login`
   直接返回该错误；`free open` 由 broker 启动失败包装为 `FreeModeError`（退出码 1），错误
   与 `free/broker.log` 中包含同一提示。其他平台不做额外环境变量检查；无头命令默认不需要
   桌面。
5. **状态目录在写入前做可写性探针。** `ensure_writable_state_dir` 负责创建 `YT_HW_HOME`
   并用临时文件实际写入探测（比 `os.access` 更能反映 ACL/只读挂载；root 下也能识别）。
   失败时抛 `ConfigError`，消息包含目录路径、原因、`YT_HW_HOME` 提示和“不会回退到当前
   目录”。`build_context` 第一步就做这个检查，普通命令与 `free open` 返回标准错误 JSON。
   **不会**回退到当前目录或临时目录。
6. **`doctor` 在不可写状态下仍输出结构化报告。** 不可写时 `collect_doctor_report` 不启动
   浏览器/不打开数据库，直接返回 `DoctorReport`：`state_dir_writable: false`、
   `state_dir_error` 为上述错误文本，`database_ok`/`browser_ok`/`session_ok` 为 `false`，
   浏览器解析、Playwright 自带 Chromium、显示环境与锁字段仍按只读探测填写，退出码 1。
   可写状态下保持旧行为：`doctor` 仍启动无头浏览器并只读 GET userinfo；退出码 0 = 全部
   正常，2 = 数据库与浏览器正常但登录态无效/不可用，1 = 其他失败。`doctor --json` 输出
   报告对象本身（无 `ok` 包裹），因此离线/无会话时退出码不保证为 0，调用方应按字段判断。
7. **`DoctorReport` 只做附加字段扩展。** 保留 `home`、`database_ok`、`browser_ok`、
   `session_ok`、`session_error`、`selected_course`、`pending_confirmations`、
   `unresolved_attempts`；新增 `state_dir_writable`、`state_dir_error`、
   `browser_channel_requested`、`browser_channel_resolved`、`browser_executable`、
   `browser_version`、`playwright_chromium_available`、`playwright_chromium_path`、
   `display`、`wayland_display`、`profile_lock`。`browser_channel_resolved` 取
   `chrome`/`msedge`/`chromium`/`null`；`browser_executable` 为绝对路径或 `null`；
   `browser_version` 从 `<exe> --version` 解析，Windows 或探测失败时为 `null`；
   `playwright_chromium_path` 为 Playwright 报告的完整 Chromium 路径（未知为 `null`）；
   `profile_lock` 只读复用 `inspect_profile_lock`，输出
   `{pid, owner, session_id, started_at}` 或 `null`，不含随机 token，也不参与加锁。
8. **用户可见文案改称“浏览器”。** `login`/`free open` 的帮助、提示、成功/失败说明从
   “Chrome”改为“浏览器”，并说明自动解析与 Linux 桌面要求。共享 profile 锁冲突提示也
   统一改为“浏览器窗口”（两类 owner 的提示与既有测试同步更新）；其余仍以 `chrome-profile`
   指代共享目录名的机器路径保持不变。文档与 skill 同步说明自动回退、显式通道、桌面要求
   与 `YT_HW_HOME`。
9. **文档、CI 与离线冒烟脚本。** README、CLI 参考、开发文档、架构与自由模式文档补充浏览器
   选择、Linux 前置条件、`doctor` 字段与状态目录规则；新增本 ADR。CI 增加
   ubuntu/windows/macos × Python 3.12/3.13 质量矩阵（冻结依赖、ruff、mypy、lint-imports、
   pytest），以及 Linux 真实浏览器 job（安装 Playwright Chromium，在 `xvfb-run` 下运行
   离线冒烟脚本与真实浏览器测试）。`scripts/linux-smoke.sh` 只用临时目录和本地夹具，不访问
   网络、不要求真实账号；`doctor --json` 只校验字段而不强制退出码 0。

## 被接受的代价与缓解

- **`auto` 的优先级会让“装了 Chrome 的机器”优先用系统 Chrome**，而不是 Playwright 自带
  Chromium；系统 Chrome 自动升级可能带来版本漂移。CI 的浏览器 job 使用
  `xvfb-run` 提供可见桌面，冒烟脚本以显式 `YT_HW_BROWSER_CHANNEL=chromium` 验证 Playwright
  自带 Chromium，并以默认 `auto` 验证自动解析；真实浏览器测试也在此 job 运行。
- **显式 `chromium` 不等于系统 Chromium**：沿用“确定性、不依赖系统包”的语义；自定义路径的
  系统 Chromium 用户需要安装自带 Chromium 或在标准路径安装。文档明确说明，错误信息给出
  安装命令。
- **可写性检查是 TOCTOU 的**：探测后磁盘仍可能变满/变只读，后续写入失败仍会报错；但前置
  检查能覆盖最常见的只读 home/文件占位场景，并给出可操作提示。
- **`doctor` 仍不是离线命令**：可写 home 时会启动浏览器并尝试只读登录探测。保持既有诊断
  语义；冒烟脚本与离线测试接受退出码 1/2 并校验 JSON 字段，不依赖网络。未来若需要完全
  离线诊断，可再增加显式 `--offline` 开关（本次不做）。
- **Linux 桌面检查只覆盖 `DISPLAY`/`WAYLAND_DISPLAY`**：Wayland/X11 的可用性还受权限、
  会话类型影响；检查只能挡住确定没有显示的常见失败。其他平台依赖 Playwright 自身报错。
- **`free open` 的桌面错误呈现比 `login` 粗糙**：由 broker 退出日志包装，退出码为 1 而非
  2，且包含日志尾部；保留 broker 失败诊断信息，卸载/清理由自由模式文档说明。后续若需要
  干净的前置错误，可在 free broker 启动前预检。
- **`doctor` 不可写报告的 `browser_ok` 为 `false`**：因为没有启动浏览器，这不代表浏览器
  不可用，只表示本次未验证；`browser_channel_resolved` 等解析字段仍可读。文档与字段语义
  已说明。

## 被否决的替代

- **保留 `chrome` 默认值，运行时启动失败再静默回退**：慢、错误不透明、可能重复启动，且
  `doctor` 无法在启动前告知实际浏览器；否决。
- **自动执行 `playwright install chromium`**：产生网络下载与磁盘副作用，可能触发系统包
  管理器；交互式安装应由用户显式执行，错误信息给出命令即可；否决。
- **新增 `doctor --offline` 或单独的诊断子命令**：本次目标是修正默认路径与诊断字段，新增
  模式会扩大接口面；用“按 JSON 字段判断 + 退出码语义”覆盖离线/CI 场景；否决。
- **状态目录不可写时回退到当前目录或临时目录**：状态（Cookie、账本、blob、预览）会分散到
  非预期位置，可能把敏感数据写进仓库；否决。明确失败并提示 `YT_HW_HOME` 更安全。
- **把浏览器解析逻辑放进 `application`/`bootstrap` 内部**：会混合平台探测与应用用例；
  独立适配器便于单测与 doctor 复用，也符合依赖方向；否决。
- **新增 `YT_HW_BROWSER_PATH` 指定任意可执行文件**：需要额外的安全/版本/权限校验与文档，
  超出本次范围；先用显式 channel 与安装提示；暂不采用。
- **把文案中的“Chrome”全部当泛称保留**：会误导 Edge/Chromium/自带 Chromium 用户，且
  无法说明 `chromium` 与系统 Chromium 的区别；否决，登录/自由模式入口文案改为“浏览器”。

## 验证

- 单元测试：`tests/unit/test_browser_env.py` 覆盖通道校验、`auto` 顺序、显式通道不回退、
  版本解析、Playwright 自带路径探测、Linux 桌面检查、状态目录探针与错误文案；`tests/unit/`
  中既有配置/会话锁测试覆盖 `YT_HW_BROWSER_CHANNEL` 与 `free open` 文案/锁行为。
- CLI 测试：`doctor --json` 在有/无浏览器、可写/不可写状态目录下的字段与退出码；`login`
  无桌面与缺失浏览器错误；`free open` 不可写目录与无桌面的错误路径；共享锁冲突仍按原
  行为提示。
- 真实浏览器与离线冒烟：`tests/integration/test_linux_browser_fixtures.py` 在本机夹具上用
  Playwright Chromium 验证 `snapshot`/`click`/`frames`/`goto` 等；`scripts/linux-smoke.sh`
  在临时 `YT_HW_HOME` 上验证 `doctor --json`、只读 home 的结构化报告与普通命令 fail-fast、
  自动/显式通道解析，并在本地 HTTP 夹具上跑真实浏览器的就绪/等待、文本点击、画布提示与
  引用失效检查。CI 的浏览器 job 在
  `xvfb-run` 下安装 Chromium 并执行上述脚本与测试。
- 文档检查：README/docs/skills 不再有“无条件需要 Chrome”的陈述；ADR 0009 的锁提示文案已
  改为中性“浏览器”，ADR 0008 保留历史措辞并加注指向本 ADR；YAML 语法、脚本 `bash -n`、
  CI 命令均在本地核对。
