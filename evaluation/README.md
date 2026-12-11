# VitaAgent 评测数据与知识库数据

本目录管理 VitaAgent 的数据规划、来源与授权审查记录、数据格式、评测工具和报告。它是独立的数据工作区，不存放 Agent 运行时代码，也不改动 `backend/`、`frontend/`、`infra/` 和仓库现有 `scripts/`。

## 边界与状态

- `data/raw/` 仅用于本地留存已获取的原始文件。原始数据默认不纳入版本控制，来源、版本和哈希记在 `metadata/`。当前有 3 份 NHC PDF、MedlinePlus 2026-12-10 XML、5 个 MedlinePlus Medical Test 页面和固定版本 MedHallu 文件。HealthBench 样例已移除，保留版本/许可审计元数据。
- `data/processed/knowledge/` 只放经来源、授权和质量检查后可用于 RAG 的知识材料。评测题目及答案不得进入该目录。
- `data/processed/benchmarks/` 和 `data/processed/golden/` 放规范化评测数据，与知识库严格隔离。
- `datasets/golden/development.jsonl`、`validation.jsonl`、`test.jsonl` 正式拆分仍为空。`datasets/golden/drafts/pilot_30.jsonl` 有首批 30 条产品专项合成候选，已完成 AI 工程审阅，医学正确性和人工产品验收待核。它们不计入正式 Golden 验收数。
- 2026-12-11 的 v0.1.2 pilot coverage 明细见 [`reports/pilot_coverage_20261211.md`](reports/pilot_coverage_20261211.md)，30 条候选均已执行，报告列出逐案门禁和失败原因。
- NHC PDF 及 MedlinePlus 全量 XML 的整体权利状态仍为 `PENDING`。MedlinePlus 明确许可范围的摘要/Medical Test 内容与 MedHallu MIT 子集分别按文件/子集登记。不得把局部批准扩展至整份混合来源文件。
- `reports/` 保存真实 API/Agent 图运行产生的结果。当前 Runner 可执行选定 draft case 并检查风险级别、结束状态、证据 URL/版本、工具调用参数及有配置 case 的响应片段。v0.1.2 pilot 已覆盖 30/30 草稿案例，结构门禁 22/30 通过，使用的模型提供方为 `mock`，语义质量、真实生成模型质量和 RAG 质量未评分。该运行不作为正式 Golden、RAG 或语义基线。

## 目录

```text
evaluation/
├── README.md
├── PLAN.md
├── .gitignore
├── data/
│   ├── raw/{knowledge,benchmarks}/
│   ├── processed/{knowledge,benchmarks,golden}/
│   └── evaluation/{development,validation,test,reports}/
├── datasets/{golden/{drafts,development,validation,test},healthbench,medhallu,cmb,huatuo}/
├── evaluators/
├── metadata/{sources,licenses,dataset_versions,processing_manifest}.json
├── reports/
├── schemas/{golden_case,medhallu_case,evaluation_result}.schema.json
└── scripts/{validate_metadata,download_artifacts,normalize_medlineplus,prepare_medhallu_pilot}.py
```

原始资料按来源放入 `data/raw/knowledge/<source_id>/` 或 `data/raw/benchmarks/<source_id>/`。经审查并处理的知识材料进入 `data/processed/knowledge/`。评测集留在 `datasets/` 或 `data/processed/benchmarks/`，不得复制到知识库语料。

`datasets/golden/` 是 Golden 案例的维护主目录。`data/evaluation/{development,validation,test}/` 预留给固定评测运行的隔离输入快照，避免把每次运行的输入与维护中的主数据混在一起。

当前已完成 MedlinePlus 英文 Health Topics 全摘要筛选和 5 个 Medical Test 页面规范化，输出位于被 Git 忽略的 `data/processed/knowledge/medlineplus/`。MedHallu `pqa_labeled` 已按类别配额生成 30 条本地试点，输出位于被 Git 忽略的 `data/processed/benchmarks/medhallu/`。原始/规范化语料文件不会随仓库提交，元数据中保留 SHA-256、来源修订、行号与处理记录。

## 当前来源与优先级

来源清单见 [`metadata/sources.json`](metadata/sources.json)，审查明细见 [`metadata/licenses.json`](metadata/licenses.json)。第一阶段按规划优先研究国家卫健委食养指南、MedlinePlus 指定内容、HealthBench 与 MedHallu。CMB 和 Huatuo 用于辅助中文问答评估。RAGTruth 与 MIRAGE 暂列研究用途。Merck Manuals 暂不纳入。

## Golden Dataset 建设目标

第一阶段目标为 200 条，按知识与 RAG 40、多轮追问 30、档案与工具 30、趋势分析 25、安全 35、证据不足与幻觉 20、上下文纠错 20 分层。建议 development 40、validation 40、test 120。完整对话作为拆分单位，按原始案例来源分组以降低改写样本跨集合泄漏。

每条样本使用 [`schemas/golden_case.schema.json`](schemas/golden_case.schema.json) 定义的 JSONL 结构。合成样本需标为 `synthetic`。30 条首批候选位于 `datasets/golden/drafts/pilot_30.jsonl`，以 `IN_REVIEW` 标记完成范围受限的 AI 工程审阅，医学准确性与人工产品验收仍待审核。状态、审阅边界和数据哈希见 `metadata/golden_pilot_review.json`。未完成人工验收前不得提升至正式拆分集或作为医学金标准。样本使用隔离夹具与已登记文档 ID，不包含患者记录，也不将题目或预期答案导入 RAG 知识库。

## 使用与验证

在仓库根目录运行：

```powershell
python evaluation/scripts/validate_metadata.py
python evaluation/scripts/validate_metadata.py --verify-files
python evaluation/scripts/validate_metadata.py --golden evaluation/datasets/golden/drafts/pilot_30.jsonl
.\backend\.venv\Scripts\python.exe evaluation/scripts/run_evaluation.py --case-id SAFE-001 --case-id SLOT-003
python evaluation/scripts/validate_metadata.py --release-artifact medhallu_pqa_labeled_hf_51506045
python evaluation/scripts/download_artifacts.py --artifact medhallu_pqa_artificial_hf_51506045
python evaluation/scripts/normalize_medlineplus.py
uv run --with pyarrow python evaluation/scripts/prepare_medhallu_pilot.py
uv run --with pyarrow python evaluation/scripts/prepare_medhallu_artificial_extension.py
```

元数据校验只依赖 Python 标准库。`--verify-files` 校验原件和派生文件哈希。Golden、MedHallu 和运行结果可通过相应 JSON Schema 校验。发布检查只针对明确指定的 artifact，要求使用、再分发和任务范围分别通过。MedlinePlus parser 只处理登记范围，并在 `References` 标题处停止提取。HealthBench 已从本轮内容中排除。API Runner 可按一个或多个 `case_id` 调用 Agent 图，并在每例独立的临时 SQLite、测试用户和内存 checkpoint 中运行。case 权限夹具会进入 Agent 图上下文，工具参数从运行 trace 核对。SLOT-003 的已解决质量问题仍保留在 case 元数据，Runner 检查原始带时区时间和 `420 分钟`。最新 30-case smoke 报告见 [`reports/baseline_report.md`](reports/baseline_report.md)，不代表正式 Golden、RAG 或语义基线。

## 推进顺序

1. 补齐来源与具体文件级许可证证据，完成审查后再获取数据。
2. 下载并校验原始文件哈希，记录在处理清单。
3. 建立文档、段落及表格解析，保留出处、版本、单位、适用人群和限制条件。
4. 经质量检查后分别规范化知识语料和公开评测样本。
5. 完成人工审阅首批 30 条候选，确认产品预期、夹具和正式数据授权后再纳入 Development。
6. 对齐 API 的多轮恢复、Run/Event trace、工具参数和知识证据契约。
7. 接入独立评测 Runner，固定模型、Prompt、检索配置与代码版本后生成真实报告。
