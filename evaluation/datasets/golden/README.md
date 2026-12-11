# Golden Dataset

首批 30 条候选位于 `drafts/pilot_30.jsonl`，覆盖健康知识与 RAG、多轮追问、档案工具、趋势分析、安全、证据不足和上下文纠错。样本由隔离的合成夹具构成，不含真实患者记录。知识问题引用 `data/processed/knowledge/medlineplus/medical_tests_en.jsonl` 中已登记的文章 ID、来源 URL、快照版本与文件哈希，完整答案仍只存在于 Golden 草稿。

本批完成 AI 工程审阅，状态为 `IN_REVIEW`。人工产品验收及临床/医学正确性审核状态为 `PENDING`。审阅记录、案例哈希、许可状态和数据集哈希见 `../../metadata/golden_pilot_review.json`。该文件不是 `MANUAL_REVIEW` 结果，也不声称有人类或临床审核通过。未完成所需人工审核前，本批不计入正式 Golden 验收数量，不放入 `development.jsonl`、`validation.jsonl` 或 `test.jsonl`。

三份正式拆分文件目前为空，须在候选通过审核并冻结版本后按 `PLAN.md` 的 200 条规划继续分批建设。拆分以完整对话和 `split_group` 为单位。
