# ADR 0009：自由模式共享默认登录 profile，并用跨进程锁串行化

- 状态：已采纳并实现
- 日期：2026-12-26
- 关联：[ADR 0008](0008-free-mode-page-execution-plane.md)、[架构 §10](../architecture.md)、[自由模式说明](../free-mode.md)
- 取代：ADR 0008 中「自由模式使用独立 `free-profile`、不借用默认 `chrome-profile`」的边界

## 背景

ADR 0008 为自由模式选了独立的 `free-profile`，理由是隔离：自由模式没有策略闸门，页面脚本、
localStorage、过期 Cookie 和实验不会影响默认模式。但用户的本意是**复用默认模式已有的登录
会话**：独立 profile 意味着首次还要在自由窗口重新扫码，而且同一账号要维护两份登录态。这对
实际使用造成的摩擦高于它带来的隔离收益。

共享登录态后，默认模式和自由模式会碰同一个 `YT_HW_HOME/chrome-profile`。两个实际问题是：

1. Playwright 的 persistent context 会独占 `user_data_dir`。一个模式开着 Chrome 时，另一个
   模式再启动会得到底层 launch 错误，或者在同一个 Chrome 进程/配置上产生不可预期的行为。
2. 共享意味着登录态的改动是双向的：退出登录、过期、安全验证、切换账号、页面脚本对
   Cookie/localStorage 的修改，两边都会看到。

## 决策

1. **自由模式复用默认登录 profile。** `yt_hw.adapters.free.broker` 的
   `BrowserSession` 使用 `DataPaths.browser_profile_dir`（`YT_HW_HOME/chrome-profile`），
   不再使用 `free-profile`，也不再创建该目录。默认模式在两个窗口之一登录后，另一个模式
   直接复用；若默认 profile 尚未登录，在自由窗口里由本人扫码一次即可。旧的
   `free-profile/` 不读取、不迁移、不自动删除。
2. **每个 `BrowserSession` 在整个生命周期持有跨进程 profile 锁。** 锁文件在
   `YT_HW_HOME/chrome-profile.lock`（即 profile 目录旁的 `<profile 名>.lock`）。获取时机
   在启动 Playwright 之前，释放在 Chrome context 与 Playwright 都关闭之后；启动失败、正常
   `close()`、`login` 结束或退出都释放。默认模式和自由模式走同一个 `BrowserSession`，所以
   两个方向都被同一把锁覆盖。
3. **锁是带主人信息的原子文件。** 通过 `O_CREAT | O_EXCL` 创建 JSON，记录
   `version`、`pid`、`owner`（`default` 或 `free`）、`session_id`（free 才有）、
   `started_at`、随机 `token`。释放时只删除 token 仍属于自己的锁，避免误删新主人的锁。
4. **陈旧锁按 PID 存活自动识别。** 读锁后若 PID 已不存在，视为陈旧并移除后重试获取；内容
   暂时不完整（另一进程刚创建、还没写完）先给 1 秒宽限期，不立即抢占；超过宽限期仍损坏
   的锁视为陈旧并清除。Windows 用 `OpenProcess`（查询 + SYNCHRONIZE）+ `WaitForSingleObject`
   判断存活，绝不用 `os.kill(pid, 0)`。
5. **双向冲突提示。** 锁被活着的进程持有时抛 `ProfileInUseError`（继承
   `SessionUnavailable`，默认命令退出码 2）。消息按 owner 给出可操作指令（措辞随
   ADR 0010 改为中性的“浏览器”，不再特指 Chrome）：
   - 被自由模式占用 → “请先运行 `yt-hw free close`，或关闭自由模式浏览器窗口后再试”；
   - 被默认模式占用 → “请等待该命令结束或关闭登录窗口后，再运行 `yt-hw free open`”。
   `free open` 在 `open_free_session` 里先读锁做预检，直接返回 `FreeModeError`（退出码 1）；
   broker 内 `BrowserSession.start()` 再检查一次，覆盖预检与启动之间的竞态。默认命令由
   `BrowserSession.start()` 直接抛 `ProfileInUseError`。
6. **其余隔离保持不变。** `state.db`、`blobs/`、`free/sessions/<id>/`、journal 脱敏、loopback
   控制通道、import-linter forbidden contract 都不变；共享的只有登录 profile 及为它加的锁。
   默认模式的策略闸门、确认、attempt 账本和对账也不因本 ADR 改变。

## 被接受的代价与缓解

- **默认模式和自由模式不能同时运行。** 这是直接共享同一个 Chrome profile 的硬约束；锁把
  冲突变成明确提示而不是底层错误。需要同时用时应先关闭一个；不再提供独立 `free-profile`
  选项（将来如需并发，可另做登录态快照导入，而不是共享实时 profile）。
- **共享登录态会互相影响。** 用户在自由窗口里退出登录或切换账号会改变默认模式的登录身份；
  自由窗口里的页面脚本也可能改写默认 profile 的 Cookie/localStorage。缓解方式是明确的
  skill 规则（不要在自由窗口退出登录、切换账号或改账号设置，除非用户明确要求）和用户
  心智：默认模式不再承诺登录态不受自由模式影响；页面层面仍按各自规则运行。
- **没有账号身份绑定或切换保护。** 这不是本 ADR 解决的；切换账号后的课程/提案不一致风险
  由用户授权与规则层承担。后续如出现真实问题，可在 `free open` 或默认启动时增加身份检查/
  警告，但不在本次范围。
- **profile 损坏或持锁进程异常死亡。** 进程死亡后锁按 PID 存活自动失效；Chrome 自身对
  同一 user-data-dir 的持久化失败仍需用户按提示重试/重开。锁文件不应手动删除，除非确认
  所有 yt-hw/Chrome 进程都已退出而锁仍报错。

## 被否决的替代方案

- 保留两个 profile（ADR 0008 原方案）：用户仍须二次扫码，违背本次需求。
- 把默认登录态复制/导入到 `free-profile`：可以保留并发与默认隔离，但只是一次性快照，
  需要处理 storage_state 未必覆盖的 IndexedDB/Service Worker，且默认重新登录/退出不会同步；
  留作将来需要并发时的独立能力，不与本决策混用。
- 靠 Chrome 自身的 profile 独占报错、不加锁：错误信息不友好，且不能保证失败发生在启动
  Playwright 之前。

## 验证（本次实现）

- 纯函数/文件测试：获取/释放/幂等、只删除自己的 token、活主人冲突消息（双向）、死 PID
  陈旧锁接管、旧/损坏锁清理、无主 owner 的消息。
- `BrowserSession` 假 Playwright 测试：实例在启动时写锁（默认/自由两种 owner），另一模式
  启动得到正确的 `ProfileInUseError`；关闭后释放；Playwright 启动失败时也释放锁。
- `free open` 预检测试：默认模式持锁时得到含“默认模式 / 等待该命令结束”的
  `FreeModeError`，自由模式持锁但无管理状态时得到含 `yt-hw free close` 的提示，且不会调用
  子进程启动。
- 真实本机冒烟（临时 `YT_HW_HOME`）：在默认 `chrome-profile` 里种一个带过期时间的非敏感
  测试 Cookie，`free open` 后 `eval document.cookie` 能看到它且 state 的 `profile_dir` 是
  `chrome-profile`、没有创建 `free-profile`；自由模式持锁时默认 `login` 返回
  `ProfileInUseError`（退出码 2）；默认 `login` 持锁时 `free open` 返回含默认模式提示的
  `FreeModeError`（退出码 1）；`free close` 后锁文件与状态文件都消失，默认 `login` 结束后锁
  也释放。临时目录和测试 Cookie 均已删除。
