# 课程资料库 M0 契约夹具

本目录全部是**合成数据**：ID、名称、文本、选项、答案和 URL 均为手写占位值，不代表任何真实
账号、课程、考试或教师资料。它们只保留 M0 实测确认的字段名、嵌套关系与类型，并作为
已实现的 `library` 适配器、规范化器和回归测试的冻结契约；不是完整平台响应，也不是 API
文档下载。

依据见 [ADR 0004](../../../docs/adr/0004-readonly-library-m0-contracts.md)。真实探测的原始
响应、截图、账号/课程标识和个人作答只留在运行者的临时目录，未进入仓库。

| 文件 | 覆盖的契约 |
|---|---|
| `chapter_tree_attachment.json` | 附件型课程章节；分组节点缺少 `leaf_type`；按 `leaf_list` 递归；额外放入深度 3 与未知类型 99 的稳健性用例 |
| `chapter_tree_cards.json` | 在线课件课程的章节；类型 5/7/8 与考试节点上的附加对象 |
| `leaf_info_samples.json` | 附件下载列表（`.ppt`/`.pptx`）、练习 ID + `sku_id`、在线课件 `cards_id`（`leaf_type_id`）、旧考试、课堂节点 |
| `student_cards_sample.json` | `cards/cover` 与 `cards/detlist`；幻灯片文本 `Paragraphs/Lines/Texts`、图片、内嵌媒体、双质量 `playurls`、未作答内嵌题 |
| `exercise_answer_fields.json` | M3 纯函数规则矩阵：已判对、最后一次答错后揭示、仍可重答、主观题和未作答时官方答案字段与个人反馈字段的差异 |
| `legacy_exam_review.json` | 主站封面元数据、跨域结果页的个人结果与官方 `Answer` 的区别；仅单选有官方键，主观 `Answer` 为空 |

所有 URL 使用 `.invalid` 保留域；原探测中的临时授权参数统一替换为 `REDACTED`，不要把这种
占位值改成真实签名地址。夹具中的答题数量、成绩、ID 等不是业务规则，真正规则由域代码与
适配器测试表达。
