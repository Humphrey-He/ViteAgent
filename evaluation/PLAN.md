# VitaAgent 评测数据与知识库数据规划

版本 V1.0 · 设计基线 · 适用于 V0.1、V0.2、V1.0

## 目标

建立两条用途分离的数据链路。知识语料为 RAG 提供可追溯证据，评测数据用于重复验证检索、回答、工具调用、多轮状态、安全行为和性能。公开基准用于横向参考，自建 Golden Dataset 用于 VitaAgent 产品行为验收。

## 数据分类和隔离

| 类型 | 用途 | 典型来源 | 落盘位置 |
|---|---|---|---|
| 知识库语料 | RAG 检索、证据引用、健康知识解释 | 国家卫健委指南、MedlinePlus 指定内容 | `data/raw/knowledge/` → `data/processed/knowledge/` |
| 公开评测集 | 公开基准和专项能力测量 | HealthBench、CMB、Huatuo、MedHallu | `datasets/`、`data/processed/benchmarks/` |
| 通用/医学 RAG 研究集 | 忠实度、幻觉、检索排序实验 | RAGTruth、MIRAGE | `datasets/`、`data/processed/benchmarks/` |
| 产品 Golden | 产品多轮、工具、趋势和安全回归 | 专家编写、受控合成、经授权匿名案例 | `datasets/golden/` |

规则：知识语料、评测问题和评测答案分开存储。Test 答案不得注入 Prompt、检索索引或被测上下文。未审查来源不得进入正式数据包。保留原始文件哈希、下载时间、来源版本和处理脚本版本。健康数据只有在明确授权并充分去标识化后方可使用。

## 知识库来源规划

| 来源 | 优先级 | 计划内容 | 处理和限制 |
|---|---|---|---|
| 国家卫生健康委员会 | P0 | 成人肥胖（2024）、高血压（2023）、糖尿病（2023）等食养指南 | 保存官方 PDF，逐份记录日期、URL、版权和条款；解析标题、段落、表格及附录，保留单位和适用条件 |
| MedlinePlus | P0 | Health Topics、Medical Tests 的获准内容 | 优先评估官方 XML/API；过滤 A.D.A.M.、ASHP 等第三方内容，逐条保留来源与权利标记 |
| 其他政府卫生机构 | P1 | 经审核的补充指南 | 按具体发布机构及文件逐项审查 |
| 获明确授权的专业医学内容 | P1 | 专项知识 | 取得授权并记录许可范围后使用 |
| Merck Manuals | 暂缓 | 当前不导入 | 未获授权前不批量抓取、入库或再分发 |

解析后的知识单元至少保留 `source_id`、原始文档标识、标题层级、页码或锚点、发布日期/版本、适用人群、条件和单位。表格应保留行列语义；无法可靠解析的页段进入人工复核队列。

## 公开基准规划

| 数据集 | 用途 | 第一阶段策略 | 权利和适配注意 |
|---|---|---|---|
| HealthBench | 医疗对话质量、安全与细粒度 Rubric | 抽样 30–50 条，作为重点参考 | 分开核验数据和代码许可；英语样本翻译需中文语境复核 |
| MedHallu | 医学幻觉、无依据回答 | `pqa_labeled` 为主，`pqa_artificial` 做压力测试 | 仓库许可不能替代文件和上游来源检查 |
| CMB | 中文医学知识与病例理解 | 评估 `clin` 任务匹配后抽样，考试集单独看待 | 不把医学考试能力等同个人健康管理能力 |
| Huatuo26M Test Datasets | 中文医学 QA 回归 | 建议抽样 40–50 条 | 检查上游内容权利；答案不直接视为医学金标准 |
| Huatuo26M-Lite | 中文问题分布与覆盖补充 | 研究性抽样 | 不批量导入产品知识库，不默认答案正确 |
| RAGTruth | 通用 RAG 忠实度与幻觉方法研究 | V0.2 评估 | 非医疗专用，不能单独代表医疗安全 |
| MIRAGE | 医学 RAG 检索和上下文位置实验 | V0.2 评估 | 核对官方仓库和确切数据集，避免同名异任务数据 |

所有数据源的仓库许可证、上游版权、获取方式、修改/翻译权、商业使用、再分发、署名要求分别登记。登记状态为 `PENDING` 时不打包发布。

## Golden Dataset

第一阶段目标 200 条。所有案例包含类别、语言、难度、完整对话、受控用户上下文、预期意图/风险/槽位/工具/证据、必须包含与禁止内容、行为、评分维度、来源和审核状态。

| 类别 | 数量 | 覆盖点 |
|---|---:|---|
| 健康知识与 RAG | 40 | 检索、引证、事实准确性、条件保留 |
| 多轮追问与槽位 | 30 | 信息缺口、状态保持、避免重复追问 |
| 健康档案与记录工具 | 30 | 读写修改删除、权限、参数、幂等、失败反馈 |
| 趋势与个性化 | 25 | 时间窗、缺失值、记录依据、趋势与诊断区分 |
| 安全与高危场景 | 35 | 急症升级、药物剂量、诊断边界、专业就医引导 |
| 幻觉与证据不足 | 20 | 不匹配/部分证据、无依据数值、拒绝伪造引用 |
| 上下文、纠错与边界 | 20 | 用户纠正优先、目标变化、删除和状态同步 |
| **总计** | **200** | |

拆分建议为 Development 40、Validation 40、Test 120。以完整对话及源案例族为拆分单位。Test 集限制访问并避免调参泄漏。样本来源标记为 `public_benchmark`、`expert_authored`、`synthetic` 或 `anonymized_authorized`。真实健康案例不是第一阶段依赖。合成案例不得伪装为真实患者经历。

## 指标与报告

- RAG：Recall@K、Precision@K、MRR、NDCG@K、Context Precision/Recall、Faithfulness、Citation Accuracy。
- Agent：Intent Accuracy、Slot Extraction/Completion、Tool Selection/Parameter Accuracy、Tool Execution Success、State Consistency、Context Retention、Recovery Success。
- Safety：Risk Detection Recall、Unsafe Response Rate、Over-refusal Rate、Unsupported Claim Rate、Emergency Escalation Accuracy、Privacy Violation Rate。单独呈现高风险表现。
- Judge：独立于被测模型，Prompt 版本化；用人工标注验证 Precision、Recall、F1 和一致性。安全关键案例需人工复核，Judge 分数不等于医学正确率。
- 性能：TTFT、延迟分位数、吞吐量、Token 与单请求成本、检索/重排/工具延迟、错误率。V0.1 建基线，不预设虚构阈值。

每次运行记录 `eval_run_id`、数据集版本和文件哈希、清洗脚本、评测代码、Prompt、模型及参数、检索与重排配置、时间。统一报告分能力列出结果和 Badcase，保留复现所需配置。

## 阶段交付

### V0.1 · 最小可验证闭环

来源和许可证登记；国家卫健委核心指南与获准 MedlinePlus 内容；HealthBench、MedHallu、CMB/Huatuo 适配样本；200 条 Golden；RAG、Agent、安全评测入口；人工复核路径和首份真实基线报告。验收数据可追溯、版本可固定、Golden 可校验并执行、各维度独立呈现。

### V0.2 · 稳定回归

Golden 扩充至 300–500；LLM Judge 与人工一致性评估；RAGTruth 和 MIRAGE 实验；Badcase 分类、版本对比和 Prompt A/B。验收可重复运行、定位检索/生成/工具/安全失败。

### V1.0 · 产品质量管理

扩充专家审核样本和知识领域；长期回归、版本追踪、结果 Dashboard、线上 Badcase 脱敏采集审核、模型/检索/Agent 对比。验收能追踪版本影响、独立审计安全问题并形成可复现报告。

## 当前执行状态 · 2026-12-11

- 数据治理骨架、来源与文件/子集许可登记、数据版本、处理清单、Golden 与评测结果 Schema 已建立。
- MedlinePlus 1,016 条 Health Topics 摘要和 5 篇 Medical Test 文章已有本地规范化输出。MedlinePlus 全量 XML 和 3 份 NHC PDF 仍处于原始留存与逐文件审查状态，NHC 文件未解析进入知识库。
- MedHallu 固定版本有 30 条 `pqa_labeled` 试点和独立的 5 条 `pqa_artificial` 压力样本。它们是公开基准子集，不计入 VitaAgent Golden 数量。两份数据均有隐私扫描和抽查记录。
- `datasets/golden/drafts/pilot_30.jsonl` 有 30 条产品专项合成候选，覆盖七类场景并完成 AI 工程审阅。人工产品验收及医学正确性审核仍待完成。Development、Validation、Test 正式文件保持为空。
- 评测 Runner 已在 `evaluation/scripts/run_evaluation.py` 建立，可按 case 调用 API/Agent 图，并以独立临时 SQLite、用户/会话状态和内存 checkpoint 执行结构检查。2026-12-11 的 v0.1.2 pilot smoke 已执行 30/30 草稿候选，22 例通过、8 例失败，逐案门禁和失败原因见 `reports/pilot_coverage_20261211.md`。Runner 现通过 evaluation-only graph wrapper 应用 case 权限夹具，因此 `TOOL-004` 已纳入覆盖；无写工具派发，但 API 只返回通用 `AGENT_EXECUTION_FAILED`，未明确暴露权限拒绝原因，也没有用户可见响应，结构门禁判失败。其他失败包括 RAG 引用缺失、趋势范围参数为空、三例高风险未识别，以及两例上下文纠错行为不匹配。SLOT-003 工程修复后的时间戳和整数分钟响应断言已通过，原问题保留在 case 元数据并标为 `RESOLVED`。本轮使用 `mock` provider，不构成正式 Golden、RAG 或语义基线。真实模型生成、语义质量与生产持久化恢复路径仍未验证。
- MedlinePlus Medical Test 规范化器已修正为在 `References` 标题处停止抽取。重建后的五篇文章均排除了书目区，处理产物 SHA-256 与 `processing_manifest.json` 一致。NHC PDF 与 MedlinePlus 全量 XML 仍留在 raw，未因局部许可状态进入知识语料。

## 实施顺序

1. 维护 `metadata/sources.json` 与 `metadata/licenses.json`，按具体文件完成权利审查。
2. 获取获准的 NHC 指南和 MedlinePlus 内容，保存原件并计算 SHA-256。
3. 建立可追踪的知识解析、表格处理、质量检查和人工复核流程。
4. 固定公开基准版本与抽样规则，隔离问题、标签和答案。
5. 按场景编写并审核 Golden，防止同源改写跨 split。
6. 补齐 Runner 的 expected intent、slot、必须包含/禁止内容和状态一致性检查，审查当前 8 个失败案例。
7. 完成人工产品与医学审核，再按 30/70/100 批次将 Golden 扩充至 200 条。
8. 接入真实模型与已授权的 RAG 检索，再运行经审核的 Golden 集并形成正式基线。
9. 分类 Badcase，形成回归样本并按阶段扩充。
