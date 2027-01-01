# 主观题：提案、确认与单次提交

主观题走一条与客观题 `run` 独立的受控流程：

```text
Agent 起草答案单
  -> subjective propose   本地校验、附件固化、HTML 预览、生成 READY 提案
  -> 向用户展示摘要与风险，用户明确授权提交这份提案
  -> subjective approve    用户本人交互确认，或 Agent 用 --yes --json 代跑；只记录精确答案哈希
  -> subjective submit     上传已确认的附件，写入 attempt，然后只 POST 一次
  -> GET 对账              submitted / graded / not_applied / unknown
```

**没有 `auto` 模式。** 不会进入客观题 `run`；未确认的提案不会上传或提交。未获最终授权前，
Agent 只调用 `questions`、`preview` 和 `propose`；必须先向用户展示这份提案的
摘要、预览和风险，取得用户针对这份提案的明确最终授权，之后才可以运行
`subjective approve <proposal_id> --yes --json` 与 `subjective submit <proposal_id> --json`
代为确认并单次提交；用户也可以自己在终端交互确认。不要用输入管道/重定向伪造确认。

## 命令

```powershell
yt-hw subjective questions --json
yt-hw subjective questions --leaf <leaf_id> --json
yt-hw subjective preview --answers .\subjective-answers.json --json

yt-hw subjective propose --solver agent --answers .\subjective-answers.json
yt-hw subjective list
yt-hw subjective approve <proposal_id>                  # 用户本人交互确认
yt-hw subjective approve <proposal_id> --yes --json     # Agent 在取得明确最终授权后
yt-hw subjective submit <proposal_id> [--json]
yt-hw sync --release <attempt_id> [--yes] [--json]     # 用户核对页面未提交并授权后的人工释放
```

退出码：`propose` / `list` 本地错误为 1；`approve` 取消或 `submit` 被策略挡住为 2；
`submit` 结果未决为 3；已结算（含明确 `not_applied`）为 0。任何情况下都不会自动重发 POST。

`subjective preview --answers` 是纯本地入口：只校验答案单、写预览，不生成提案、不复制 blob、
不上传。它适合在 `propose` 前反复改稿。

## 读取待答主观题

`subjective questions` 只读刷新待办和题目，只返回状态为 `open` 的主观题：

- `problem_id`、`fingerprint`、`index`、`type`、`type_text`、`score`、`stem`
- `allow_results`：平台返回的允许作答方式，例如 `text`、`pic`、`file`
- `links`：题干外部链接，包含 `url`、`text`、`title`
- `images`：题目图片的本地 blob 路径
- `remaining`、`state`、作业 `deadline`

它不创建提案或提交尝试，也不会调用 `problem_apply`。目前不支持 `pic` 图片作答；
`text` 与 `file` 可以提交。

## 答案单

Agent 根据题目写本地 JSON 答案单：

```json
{
  "problem_id": "<problem_id>",
  "fingerprint": "<从 subjective questions 原样复制>",
  "content_text": "正文可选；纯文本，CLI 会转义并转成安全 HTML",
  "attachments": [
    {"path": "D:/path/to/answer.pdf"}
  ],
  "explanation": "可选；仅用于审计和用户阅读"
}
```

- `problem_id`、`fingerprint` 必填；指纹不匹配或题目已变化会被拒绝。
- `content_text` 与 `content_html` 只能二选一；两者都没有时必须有附件。
- `content_html` 只保留有限安全标签（段落、列表、表格、`pre`/`code`、安全 http(s) 链接等），
  脚本、样式、事件属性、`javascript:` 链接和内嵌图片会被移除。
- 附件只接受本地路径；相对路径相对于答案单文件所在目录。最多 10 个附件、总大小最多 1GB；
  空文件和目录会被拒绝。
- `preview` 计算文件名、大小、MIME 类型、SHA-256 和来源路径；`propose` 用同一验证逻辑，
  并把附件复制到本机 content-addressed `blobs/` 目录。之后确认、上传都只读该不可变 blob，
  不再读取原路径，所以提案后改原文件不会改变已确认内容。

## 提案与用户确认

`subjective propose` 生成 `kind=subjective` 的 `AnswerProposal`，其中 `answers=null`，
`subjective` 保存最终正文 HTML、附件 SHA-256 列表、题目指纹、预览路径和 `answer_hash`。
`answer_hash` 绑定 `problem_id + 最终正文 HTML + 按顺序的附件 SHA-256`。提案状态为 `ready`，
此时**不会上传附件、不会发送 POST**。

`subjective approve` 记录用户对这份精确答案的确认（不上传、不提交）：

1. 用户本人运行时，在终端显示题目、答案哈希、正文长度、附件清单（含 SHA-256）、预览路径，
   并用交互式确认询问是否记录这份答案；
2. Agent 运行时，必须先向用户展示 `proposal_id`、预览路径、正文/附件摘要、`answer_hash`、
   剩余次数与截止时间，并说明风险：提交会消耗一次作答机会，提交后通常不能修改或撤回；
   平台故障或网络超时会停在未决状态，工具不会自动重发。用户在看到摘要后明确同意提交
   这份提案，Agent 才可运行 `yt-hw subjective approve <proposal_id> --yes --json`；
   不拿开头笼统的“帮我做作业/做完提交”当作最终授权；
3. `--yes` 跳过终端询问，`--json` 必须与 `--yes` 同用（否则报 `ConfigError`、退出码 1）；
   成功返回 `Confirmation` JSON（含 `proposal_id`、`answers_hash`），不发起网络请求。
4. 确认后才写入 `Confirmation`，其 `answers_hash` 等于该主观题的 `answer_hash`。

`--yes` 不是自动提交开关，只表示调用方已完成展示并取得用户授权；Agent 不得在未授权时
使用，也不得用 `echo y |`、输入重定向或脚本伪造默认的交互式确认。

`approve` 不提交。若当前题目不再是 `open`、没有剩余次数、题目指纹变化、附件 blob 缺失或
预览文件不存在，会拒绝确认。如果同一题目、同一答案哈希已有确认，会复用已有确认而不重复写入。

修改答案单后必须重新 `propose` 并重新确认；旧确认不会匹配新哈希。`review approve` 只接受
客观题提案，对主观题会明确提示改用 `subjective approve`。

`subjective list` 离线列出最近的主观题提案，便于找回 `proposal_id`。

## 提交与对账

`subjective submit <proposal_id>` 的顺序：

1. 检查提案为 `ready` 主观题、确认哈希完全匹配；
2. 检查本机快照为 `open`、有剩余机会；
3. 如有附件：GET `/pc/upload_info/exercise_attachment/` 获取短期 OSS STS 凭据，解密后把
   已确认的 blob 上传到 OSS，生成 `filelist`（`fileName`、`fileUrl`、`fileType`、
   `fileSize`、`_fileSize`）；上传失败尚未提交，可稍后重跑；
4. 重新 GET 当前作业，校验题目指纹、状态、剩余次数和确认仍然有效；
5. 先把真实 `filelist` 与正文写入本地 `AttemptRecord`（`prepared`），再 POST 一次
   `problem_apply`；payload 顶层是 `classroom_id`、`problem_id` 与 `answer`，其中 `answer`
   是包含 `content`、`time`、`oSubject`（附件 `filelist`）的对象，与网页端一致；
6. 根据 POST 响应和后续 GET 对账。

规则：

- 纯文本提交不上传附件；附件只会在确认后上传。
- POST 只尝试一次。429、4xx 等明确未接受会记录为 `not_applied`，不自动重试；
  超时、断网、5xx 会保留 `unknown`，下次 `subjective submit` 会被未决记录挡住。
- 2xx 后最多轮询 GET 三次，检查 `my_count`、`submit_time`、`my_answer` 等平台证据：
  - 提交成功但尚未批改：`submitted`（等待批改）；
  - 平台已给分或 `status=4`：`graded`；
  - 送出不明确或 GET 看不到变化：`unknown`。
- 主观题**不使用 `is_right` 判定成绩**：已批改的主观题 `is_right=false` 也可能有分数。
- `unknown` 只能通过 `yt-hw sync` 的只读 GET 对账，或下文的用户人工核对释放解除；
  `yt-hw report` 可查看记录。
- 若平台状态显示无剩余机会、已提交或已批改，`subjective submit` 会拒绝，不会重复提交。

## 未决提交与人工核对释放

超时、断网或 5xx 后，服务端可能已经落库也可能没有；仅仅看到 GET 仍是 `state=open`、
剩余次数未变，不能由程序自动证明“未提交”，因此 `unknown` 先保留阻断，绝不自动重发。
`yt-hw sync` 只做 GET；一旦服务端出现 `submitted` / `graded` 证据就按真实结果结算。

如果用户在雨课堂网页核对后确认**未提交**、仍有作答机会，并明确授权释放这次未决记录，
可以运行：

```powershell
yt-hw sync --release <attempt_id>   # 交互确认；Agent 在用户明确授权后加 --yes --json
```

`--release` 只用于主观题 `unknown` 且不是 2xx 响应的记录；它仍会重新 GET：

- 若服务端已经出现提交/批改证据，按服务端证据结算，不记为 `not_applied`；
- 若题目仍为 `open`，才把该条记为 `not_applied`（outcome 的 `note` 标明是人工核对，
  不是服务端证明），解除本地阻断；它不会重发 POST、不会删除账本；
- `--json` 不带 `--yes` 会报 `ConfigError` 且不改记录；Agent 只能在用户明确说已核对
  页面并授权释放后调用，不能因为一次 5xx 就自行释放。

释放不是提交；之后若要再次提交，仍需重新向用户展示风险并取得明确授权。

对账和策略结果会进入同一份本机记录：`attempt` 状态为 `prepared` / `responded` /
`unknown` / `settled`；结果分类为 `submitted`、`graded`、`not_applied`、`unknown`。新增的
`subjective`/`graded` 结果也会显示在 `report` 中。

## 预览

`preview` 与 `propose` 都在 `YT_HW_HOME`（默认 `%LOCALAPPDATA%\yt-hw`）的 `previews/` 下生成
`subjective-<problem_id>-<answer_hash_prefix>.html`，并返回 `preview_path`。

预览页包含作业/题目信息、状态、剩余次数、截止时间、允许作答方式、题目指纹、题干链接、
题目图片本地路径、最终正文（已净化）、附件文件名/大小/SHA-256/本地路径和 `answer_hash`。
它是自包含 HTML：不执行脚本、不加载远程资源、没有表单，CSP 禁止外部资源。预览只是人工
检查材料，不代表提案已确认或提交。

## 边界与安全

- 不支持 `pic` 图片作答；不处理签到、讨论、考试、小组或合并作业。
- 只针对 `www.yuketang.cn`；站点结构变化、验证拦截或登录失效会失败并停下。
- 没有验证码/滑块绕过、自动重试提交或无人值守提交。
- 真实作业、答案单、附件、Cookie、token 和 STS 凭据都属于本机私密数据，不应提交到仓库
  或分享给他人；源代码和测试只使用合成题号和合成凭据。
- 上传发生在确认之后，但上传成功不保证提交成功；若上传后状态已变化，可能留下未引用的
  OSS 对象而不提交。提交本身仍受单次 POST 与未决对账约束。

安全不变量见 [architecture.md](architecture.md)；完整命令见 [cli.md](cli.md)。
