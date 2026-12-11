# VitaAgent Real LLM 接入审计

审计日期：2026-12-11
审计范围：只读检查当前仓库实现和本机模型配置字段。未调用真实模型服务，未查看密钥内容、输出或记录密钥，未修改业务代码。

## 结论

VitaAgent 已有可配置的 OpenAI-compatible Chat 客户端，真实模型只参与知识问答中的证据摘录选择。当前意图判断、上下文收集、工具选择和健康记录参数解析仍由确定性规则与代码处理。Chat API 的单次连通性记录不能证明真实模型已驱动完整 Agent 业务闭环。

Phase 2 尚未达到验收条件。优先缺口是让模型在明确的上下文边界内生成结构化、证据约束的回答，并补足真实模型参与的端到端测试和逐请求 Trace。Embedding、Reranker 与 Dashboard 不属于本次审计或 Phase 2 的前置依赖。

## 当前模型配置与调用协议

| 项目 | 审计确认 |
|---|---|
| Provider | `openai-compatible` |
| 本机模型 ID | `gpt-6.2-sol` |
| 本机 Base URL | `https://apikey.casa/v1` |
| 客户端 | Python `AsyncOpenAI`，超时 30 秒，SDK 自动重试关闭 |
| 调用入口 | `backend/app/knowledge/answer.py` 中的 `client.chat.completions.create` |
| 请求模式 | 非流式 Chat Completions，JSON Object 响应模式，温度 0，最大输出 1600 tokens |
| API Key | 本机私有配置中已设置。未查看、输出、复制或记录密钥内容 |
| Embedding / Reranker | 模型配置为空，实际知识检索走关键词路径 |

`relay:gpt-6-sol` 来自另一会话提供的模型标识，当前 ViteAgent 配置为 `gpt-6.2-sol`。仓库配置和客户端代码无法证明二者是同一模型。本次只核对了本机配置与调用协议，没有请求服务端模型清单，也没有重新调用模型，因此服务端当前是否接受该 ID 仍需通过受控的模型清单查询或真实请求确认。

仓库中的 `.env.example` 也记录了相同 Provider、Base URL 和模型 ID，但其中 API Key 为空。该示例文件不代表线上服务端模型清单。

## Agent 执行与模型职责

当前主流程如下。

1. `normalize_input` 清理本轮输入并初始化 Run 状态。
2. `safety_check` 用紧急症状词表做前置规则检查。命中后直接路由到固定转介回复。
3. `intent_router` 使用关键词规则分类，不调用模型。
4. `KNOWLEDGE_QA` 进入检索和回答流程。检索结果与本轮问题传入回答函数。
5. `PROFILE_QUERY`、`RECORD_WRITE` 和 `TREND_ANALYSIS` 进入工具子图。工具选择、字段提取、确认和参数构建由规则及业务代码完成。
6. `response_finalize` 生成工具结果对应的固定回复，或筛除不属于本次检索结果的引用。

当前模型只在第 4 步工作。Prompt 的角色是“健康资料证据选择器”，模型输入为本轮归一化问题和本次检索到的 Evidence。没有传入历史对话、已确认个人档案或健康记录上下文。输出 Schema 只有 `quotes`，每项包含 `evidence_id` 和 `quote`。模型不生成结构化解释，不选择 Agent 意图，也不发起 Tool Calling。

提示版本为 `grounded-excerpts-v1`。模型选出的证据 ID 必须存在于当前检索结果，引用文字必须逐字包含在对应 Evidence 中。无可验证摘录时流程返回证据不足提示。此机制能限制引用来源，但不能判断原文是否充分支持某项改写后的医学主张，因为当前没有自由组织的回答或主张级语义支持判定。

## 检索、工具和安全边界

检索实现支持 BM25、可选 pgvector Dense、RRF 和可选远程重排协议。当前 Embedding 未配置，所以 Dense 路径未启用。进入模型的 Evidence 来自当前查询检索结果。

健康工具通过 `TOOL_REGISTRY` 白名单执行，并使用 Pydantic Schema、权限范围、超时和审计记录。记录写入要求确认，服务端用可信请求用户 ID 建立工具上下文，记录幂等键由 `run_id` 生成。模型目前不能任意执行工具，也不参与参数抽取。

安全控制以代码规则为主。前置紧急症状词命中会绕过模型。诊断、处方、停药等请求由意图规则拒绝。生成后的 `response_finalize` 会校验引用是否来自当前 Evidence，但没有对模型生成文本做独立的后置医疗安全分类或事实主张复核。由于当前模型仅返回原文摘录，文本生成风险有限，但仍不能视作已实现的生成后安全检查。

认证提供方尚未配置。`local` 和 `test` 环境使用固定的本地演示用户，其他环境会因认证未配置而拒绝请求。因此当前可信 user ID 边界适用于本地开发流程，生产用户隔离和真实认证尚未验收。

## Trace、异步与异常处理

Run 元数据包含 Provider、模型 ID、Prompt 版本、token usage、检索模式、证据、引用、claims、风险标签和安全决策。工具事件记录工具名、经过 Schema 校验的参数和失败代码。Run 与事件通过用户范围读取，并支持 SSE 事件重放。

当前 Trace 未单独记录模型节点名、模型调用耗时、首包时间、标准化 Provider 错误类别或每个 Agent 节点的开始/完成时间。模型响应内容作为最终 Run 响应持久化，Evidence 与工具事件参数也可能含健康信息并写入 Run Event。现有实现没有记录 API Key，但健康数据和 Prompt 仍需按最小必要原则控制持久化与前端展示。

模型客户端 SDK 自动重试关闭。异步 Run worker 对网络连接、超时、临时数据库错误和 HTTP 5xx 做最多三次持久化退避重试。HTTP 429 不在当前可重试判定中。模型回答函数会将 `APIError`、Schema 校验错误和缺少响应等转换为通用失败提示。同步 Run 路径出现异常时直接置为失败，不复用 worker 的持久化退避策略。

模型调用不是供应商流式请求。应用在完整生成和校验回答后，把文本切成事件片段发送，因此暂不能测量真实模型的 TTFT 或供应商流中断恢复。取消会阻止完成状态覆盖已取消 Run，但当前代码没有向上游模型请求发送主动取消信号。

## 测试覆盖与验收证据

审计时执行了后端全量检查。

- `backend/.venv/Scripts/python.exe -m pytest -q`，31 passed。
- `backend/.venv/Scripts/python.exe -m ruff check .`，通过。
- 模型调用单测验证客户端 30 秒超时和 SDK 重试关闭。
- 回答单测用 Fake Client 验证 Schema 解析、无效引用过滤和引用来源约束。
- 全局测试 Fixture 强制 `MODEL_PROVIDER=mock` 并清空模型配置。当前套件没有真实 Provider 的 Agent 端到端调用，也没有覆盖模型限流 429、真实上下文、真实模型工具协作或真实模型 30 条 Pilot。

以往文档记录过一次 Chat API 简单请求成功。本次审计没有重新发送请求，该历史烟测不作为业务闭环验收证据。

## 已确认的问题与影响

| 优先级 | 确认问题 | 影响 |
|---|---|---|
| P0 | 模型只选择逐字原文，不生成回答，也不处理意图或工具参数 | 真实模型尚未承担用户期望的 Agent 业务决策与回答 |
| P0 | 模型输入不含会话历史或已确认的个人上下文 | 多轮追问与个性化回答不能依赖模型上下文理解 |
| P0 | 无真实 Provider 的端到端测试与 30 条真实 Pilot | 不能确认真实服务、Prompt、检索、Agent 和 Trace 的组合行为 |
| P1 | 缺少模型调用耗时、节点级记录和标准错误分类 | 线上故障难以定位，Trace 不能完整解释一次模型执行 |
| P1 | 429 不进入异步 Run 重试，且同步 Run 不走持久化重试 | 限流与同步调用失败的恢复行为不一致 |
| P1 | 没有生成后独立安全检查；工具/证据事件可能保存健康信息 | 后续生成能力扩展后缺少输出安全门，Trace 数据需要最小化和脱敏策略 |
| P1 | 当前仅为本地演示认证 | 生产环境的用户身份和档案访问隔离未验收 |

## Phase 2 最小推进方案

以下为审计后的建议顺序，不代表已实施。

1. **先封闭模型配置验收。** 在不暴露密钥的受控环境确认 Base URL、Chat Completions 协议、模型 ID、模型清单或真实请求响应，并保存脱敏结果。不得把不同会话中的模型别名视为等价。
2. **约定现有 Run Schema 内的回答契约。** 复用当前 claims、citations、evidence status、warnings 与 response 字段。模型可生成简明结构化回答和主张列表，证据 ID 只能引用本次 Evidence。无充分证据时 abstain。通过严格解析、引用 ID 校验、输出安全规则和受控失败分支后再展示结果。
3. **在模型接口确认后实现真实上下文和 Agent 工具协作。** 输入仅包含当前会话必要历史与已确认且授权的档案信息。模型只产出受约束的意图和参数候选，由现有 Router、Schema、权限范围、确认流程和 Tool Registry 验证执行。`user_id` 始终来自服务端可信身份上下文。
4. **补齐逐次调用 Trace 和故障恢复。** 为模型节点记录调用状态、耗时、token usage、Prompt 版本及脱敏错误类别。统一核对异步和同步 Run 的超时、429、5xx、取消、恢复和幂等行为。禁止持久化 API Key 和完整未脱敏健康 Prompt。
5. **完成单条端到端集成，再跑 30 条真实 Pilot。** Pilot 保存逐案例预期、实际输出、Evidence、工具事件、Trace、评分与失败原因。Mock 结果与真实模型结果分开报告。完成这批真实 Pilot 后再评估 Phase 2 是否过门。

## 任务拆分和验收门槛

| 任务 | 依赖 | 验收标准 |
|---|---|---|
| Provider 与模型 ID 核验 | 当前配置 | 脱敏记录 Provider、Base URL、协议、模型 ID、成功和错误响应。不得记录密钥 |
| 结构化证据约束回答 | Provider 核验、现有 Run Schema | 真实模型端到端回答通过 Schema；引用必须属于本次 Evidence；证据不足稳定 abstain；无效输出不泄漏给用户 |
| 上下文与工具协作 | 回答契约、认证边界确认 | 覆盖多轮追问、记录写入确认、记录查询、趋势查询；Schema 拒绝越权参数；身份来自可信上下文；写入幂等 |
| Trace 与异常恢复 | 模型调用契约 | Trace 记录模型、Prompt 版本、耗时、Token、检索、工具与错误；覆盖超时、429、5xx、取消和重放；无密钥或未脱敏健康数据 |
| 30 条真实模型 Pilot | 前述接口稳定 | 30 条逐条执行并保留实际 Trace、证据、工具、评分和失败归因；不将 Mock 结果混入 |

Phase 2 仍需独立的真实模型安全与质量评测。以上工程验收通过只说明业务链路和可观测性达到阶段门槛，不代表医学准确率已经得到证明。

## 代码证据索引

- 配置与客户端：`backend/app/core/config.py`、`backend/app/llm/client.py`、`.env.example`
- 知识回答与引用检查：`backend/app/knowledge/answer.py`
- 意图、安全、工具流程和最终回复：`backend/app/agent/graph.py`、`backend/app/agent/tools.py`
- 用户身份与 Run 上下文：`backend/app/core/auth.py`、`backend/app/api/routes.py`
- Run 元数据、异步重试和事件读取：`backend/app/api/routes.py`、`backend/app/agent/events.py`
- 测试：`backend/tests/conftest.py`、`backend/tests/test_llm_client.py`、`backend/tests/test_answer.py`、`backend/tests/test_health.py`
