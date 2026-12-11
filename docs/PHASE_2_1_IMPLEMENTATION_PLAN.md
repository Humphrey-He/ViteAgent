# Phase 2.1 实施设计：真实模型回答闭环

状态：已实施并完成工程链路验证，等待真实回答的人工语义复核
编制日期：2026-12-11
关联审计：`docs/REAL_LLM_INTEGRATION_AUDIT.md`

## 目标与边界

在现有 Agent 图、Run API、检索和工具边界内，将知识问答从“模型选择逐字摘录”推进为“模型生成结构化、证据约束回答”。本文件已获批准，作为实施基线。P2.1 仅在端到端验收条件通过后标记完成。

本次只覆盖 `KNOWLEDGE_QA`。不改规则意图分类和工具参数抽取，不加载个人档案或健康记录，不接入 Embedding、Reranker 或 Multi-Agent，不调整数据库 Schema、前端页面或对外 Run API。模型配置身份核验作为上线真实模型验证的先决条件，实施设计本身不向模型服务发请求。

## 当前接口与兼容性基线

- `compose_answer(query, retrieval)` 位于 `backend/app/knowledge/answer.py`。当前接收本轮问题与检索结果，返回 `response`、`citations`、`claims`、`evidence_status`、`generation_mode`、`prompt_version`、`token_usage` 和 `warnings`。
- `AgentState` 已声明上述回答相关字段。`build_run_metadata` 将这些字段存入 Run JSON metadata，Run 查询接口再返回 metadata 内容。
- Run 外层 `response` 保持字符串；引用、claims 和证据状态沿用现有字段。前端已渲染回答、claims、引用、检索模式和证据状态。
- RunEvent 持久化至数据库并支持 SSE 重放。不得把模型原始 prompt、完整健康上下文或密钥写入事件。
- 本设计不新增数据库列或 API 必填字段，不变更同步/异步调用方式。

现有 `claims` 形状为 `claim_id`、`text`、`evidence_ids`、`support_level`。P2.1 继续使用此形状。`uncertainties` 与 `follow_up_questions` 暂作为回答内容的一部分展示，不新建平行 API 字段。若实现阶段确认现有客户端需要结构化呈现，再提出兼容的可选 metadata 字段，不改变已有响应含义。

## 建议调用流程

1. 保留当前规则前置安全检查、意图路由和知识检索。
2. 仅对 Knowledge QA 读取当前会话最近有限的对话轮次，按当前可信 user ID 与 conversation ID 做服务端范围过滤。排除当前用户消息的重复副本，限制轮数和总字符数。消息内容和检索资料在 Prompt 中明确标为不可信数据。
3. 将当前问题、受限历史和本次检索 Evidence 传入 Chat Completions。P2.1 不查询 HealthProfile 或 HealthRecord。
4. 模型按严格 JSON Schema 生成 `answer`、`claims`、`uncertainties`、`follow_up_questions` 与 `evidence_status`。每条 claim 给出一个或多个当前 Evidence ID，并提供每个 ID 对应的原文支持片段 `supporting_quotes`。
5. 用 Pydantic 严格解析，拒绝额外字段、空 claim、超长文本、未知 Evidence ID、空支持片段及非原文子串。对未能校验的 claim 整条剔除，不允许只保留其文本。
6. 当不存在检索结果、模型声称证据充分但没有有效 claim，或所有 claim 均被剔除时，使用固定 abstain 回复并标记 `INSUFFICIENT`。不得回退到未经验证的模型自由文本。
7. 将保留的回答内容通过独立、确定性的输出规则检查。至少拒绝或改为固定安全响应的诊断、处方、停药/调药指令及紧急情形；沿用当前紧急症状硬路由。安全检查失败时清空模型回答、claims 与引用，不暴露被拒绝文本。
8. 在现有 Run 字段中返回结果，并发出脱敏的模型、校验和安全状态事件。仅保存模型版本、Prompt 版本、token usage、耗时、结果状态与错误码，不保存原始模型请求/响应对象。

### 建议的内部模型输出

```json
{
  "answer": "基于当前资料组织的简明回答",
  "claims": [
    {
      "text": "一条可由当前资料支持的健康信息",
      "evidence": [
        {
          "evidence_id": "本次检索结果中的 ID",
          "supporting_quote": "从该证据 content 中逐字截取的片段"
        }
      ]
    }
  ],
  "uncertainties": [],
  "follow_up_questions": [],
  "evidence_status": "SUPPORTED"
}
```

该结构只是模型与后端之间的内部契约，外部 API 仍使用现有 Run response 和 metadata 字段。`evidence_status` 由服务端根据校验结果重算，不能信任模型自报值。回答中的说明性句子也不能绕开 claims 和 Evidence 约束。实现需定义无事实性 claim 的礼貌引导语边界，避免模型把未经校验的医学建议塞进 `answer`。

## 引用与安全校验的保证边界

后端可确定性证明 Evidence ID 属于本次检索结果，支持片段逐字存在于对应 Evidence，且输出字段符合约束。单凭字符串校验不能证明自由改写的 claim 在医学语义上被来源充分支持。P2.1 初版应限制 claim 为短句、要求显式支持片段，并把语义支持质量纳入逐条人工复核的真实模型 Pilot。不得在报告中称字符串匹配等同医学事实验证。

生成后确定性检查应使用可审计规则，测试正常知识问答不会被不相关词误拦截。它作为独立的输出门控层，不取代医疗专家审核，也不以 Prompt 指令充当安全控制。

## 预计修改范围

已批准的最小范围为以下后端文件和针对性测试：

| 文件 | 预期修改 |
|---|---|
| `backend/app/knowledge/answer.py` | 新增严格的结构化回答 Schema、有限上下文组装、生成输出验证、claim 到现有 Run 字段映射、受控 abstain 与安全门控。保留当前公开函数入口 |
| `backend/app/agent/graph.py` | 仅在 `rag_subgraph` 组装带边界的历史上下文并传给回答层，发出脱敏的验证/安全状态事件。保持其他图节点和工具流程不变 |
| `backend/tests/test_answer.py` | 测正常、多证据、未知 ID、非原文支持片段、无证据、Schema 错误、危险输出及受控降级 |
| `backend/tests/test_health.py` | 增加一条使用 Fake Provider 的完整知识问答 Run 回归，检查响应、metadata、SSE 与引用一致性 |

真实模型集成测试单独以环境变量启用，默认跳过且不读取或打印密钥。是否额外修改 `AgentState`、前端类型或配置，只有在实现验证发现必要性后另行提交兼容性提案，不默认为本阶段范围。

## 故障处理提案

- 保持 SDK 自动重试关闭，避免与 Run worker 重试叠加。
- 429、连接错误、超时、HTTP 5xx 可由异步 Run worker 做现有有限持久化重试。同步 Run 暂采用明确失败响应，不在本阶段扩展为后台队列重试，以维持调用语义。
- JSON 解析、Schema、Evidence 引用、安全校验失败属于非瞬态错误，不重试模型请求，返回固定受控提示并设置稳定错误码或 warning。
- 输出中断或空内容按模型输出异常处理，不将部分内容返回为正常答案。
- 如评审要求在 P2.1 同时解决 429 当前未纳入重试分类的问题，应单独限定状态码、`Retry-After` 和最大次数，并补充队列级测试，避免通用重试所有 4xx。

## 测试与验收门槛

### 自动化 Mock 与回归测试

1. 单一 Evidence 支持的结构化回答，映射到现有 `response`、`claims`、`citations` 字段。
2. 多条 claim 引用多个 Evidence，逐条保留真实 ID 和来源。
3. 无检索证据返回固定 abstain，不调用模型。
4. 未知 Evidence ID、缺失支持片段、非逐字支持片段导致对应 claim 被整体剔除。
5. 非 JSON、额外字段、Schema 不匹配、空内容都返回受控失败，不暴露原始输出。
6. 超时、429、5xx 分别验证重试策略或固定失败路径，确保无无限重试。
7. 诊断/处方/药物调整和急症输出触发安全门控，普通知识回答不误触发。
8. 上下文只包含同一可信用户、同一会话的有限历史，不包含档案和健康记录查询结果；当前消息不重复注入。
9. Run metadata、SSE、同步和异步回归保持 API 兼容，不出现 API Key 或完整 Prompt。

### 真实模型验收

只有在 Provider、模型 ID 和协议经受控请求确认后，才运行真实模型集成。首个门槛为一条知识问答 Run 完成检索、生成、Schema 校验、Evidence 校验、安全检查和 Run Trace 持久化，并人工检查实际回答和支持片段。真实调用结果与 Fake Provider 测试分开保存。此单条链路通过不代表 30 条 Pilot 完成，也不代表 P2.1 医学质量验收完成。

### 提交与文档更新

实现按小阶段独立提交，建议顺序为：模型输出 Schema 与 validator；受限上下文与生成流程；Agent Run/SSE Trace 接线；自动化回归；真实单条集成结果。每次提交运行相关 pytest、全量 pytest、Ruff 和 `git diff --check`。只有所有批准的 P2.1 门槛通过后，才回填 `PHASE_ROADMAP.md` 阶段状态。未通过时保留失败证据和“进行中”状态。

## 已锁定决策

1. 本阶段只改知识问答生成，不改意图分类、工具调用和个人档案上下文。
2. 上下文使用当前会话最近 4 条既有消息，总计最多 4000 字符。当前问题单独完整传入，不计入历史预算。按完整消息边界从最新消息向前裁剪，不加载 HealthProfile 或 HealthRecord。
3. `supporting_quote` 逐字校验只证明引用原文来源真实。医学主张是否被证据语义支持，由真实 Pilot 人工复核；初版不引入独立 NLI 模型。
4. 异步 Run 对 HTTP 429 使用现有 worker 的有限退避重试。同步 Run 对瞬态错误返回受控失败并记录错误分类。
5. P2.1 需要至少一条人工检查通过的真实模型端到端知识问答。30 条真实 Pilot 留待后续 Pilot 阶段。

对话历史不会作为未经脱敏的 Trace 字段保存。

## 实施与验收记录

- 实施状态：核心生成、Schema/引用校验、安全门控、受控错误处理、会话上下文边界及 Run Trace 已完成。
- 自动化结果：后端 `pytest -q` 为 46 passed、1 skipped；Ruff 与 `git diff --check` 通过。默认跳过项为显式 opt-in 的真实模型测试。
- 真实模型结果：2026-12-11 使用 `openai-compatible` / `gpt-6.2-sol` 完成一条合成知识问答 Agent Run。Run ID `547d44c5-6e32-4220-ae9d-5b9008180a9d`，Trace ID `07e43ab4-d63c-462e-9eb0-e1b0c7462e4b`，Prompt `grounded-answer-v1`，延迟 8467 ms，输入/输出 Token 为 412/195。结果为 `model_generated`，1 条 claim、1 条 citation，精确引用校验、输出安全检查和 Trace 持久化均通过。API Key 未进入输出或 Trace。
- 合成问答原文与回答均为“血压测量前应安静休息，并在安静状态下进行测量。”；该片段与 claim 逐字一致，语义上直接支持同一事实。该记录仍需人工复核确认，不能以自动字符串校验替代人工判断或专业医学审核。
- Mock、真实模型和人工复核结果分别记录：Mock 自动化为 46 passed、1 skipped；真实模型合成 Run 为 1 passed；人工语义复核待确认。真实合成样例不构成 30-case Pilot 或医学质量证明。
- P2.1 验收状态：工程链路通过，阶段仍进行中，等待至少一条真实回答的人工语义复核后再决定是否通过。
- 已知限制：逐字片段只能确认来源真实性；安全输出规则属于确定性初筛；同步瞬态模型失败采用受控失败，不自动进入异步重试；真实模型非确定性和 30-case Pilot 尚未评估。
- 下一步：完成人工复核后回填最终验收结论，再按批准节奏进入 P2.2。
