# VitaAgent 可行性评估

## 结论

项目技术路线可行，适合采用模块化单体推进。FastAPI 负责接入与 SSE，LangGraph 负责可恢复状态编排，PostgreSQL/pgvector 负责业务数据与向量检索，Redis 用于缓存和运行态辅助。前端使用 Vite + React 能覆盖对话、档案、记录和趋势页面。

## 文档要求与本次用户请求的区别

三份附件是产品、架构和 Agent 设计基线，描述了目标能力、边界、接口和验收标准。当前开发目标是按这些基线持续实现 V0.1，并以真实测试和验收结果更新本文件。

## 可行部分

- FastAPI、Pydantic、pytest、SQLAlchemy/Alembic 能形成清晰的后端边界。
- LangGraph 适合表达多轮状态、条件路由和 Checkpoint。PostgreSQL Saver 已接入专用 Schema，实际 Checkpoint 写入已通过冒烟验证。
- PostgreSQL + pgvector 可以在一个数据库内承载业务表、知识 Chunk 和向量。Docker Compose 可降低本地启动成本。
- Hybrid RAG、Tool Registry、幂等写入、SSE 事件流和评测 Runner 都能以独立适配器逐步接入。
- 在模型服务未配置时提供确定性演示降级，有利于先验证工程链路。

## 主要依赖条件

- 真实问答需要配置模型供应商 API 密钥和模型版本。
- Dense 检索需要 Embedding 服务，Reranker 需要兼容的独立推理服务。
- 生产认证提供商与密钥管理仍未接入。API 的用户范围查询已覆盖自动化隔离测试，但测试身份由夹具注入，不能据此认定生产身份认证已验收。
- Golden Dataset、性能指标和安全指标必须通过实际数据与测试产生，不能从设计文档推定。
- 当前线上主机的 PostgreSQL/pgvector 与 Redis 兼容服务均只绑定回环地址，开发机通过 SSH 本地转发连接。VitaAgent 使用独立数据库、Schema 和低权限应用角色，避免将业务对象放入其他项目的数据库。

## 已实现与验证

- 前后端目录、环境变量模板、Docker Compose、本地启动说明。
- 线上服务 SSH 隧道脚本与本机连接配置。
- 已在云端 PostgreSQL 创建独立 `vitaagent` 数据库、`vitaagent` Schema 和无 superuser/createdb/createrole 权限的 `vitaagent_app` 登录角色，并在专用数据库中启用 pgvector。应用环境变量使用该角色连接专用库。
- OpenAI 兼容 Chat/Embedding 客户端已实现并设置有限超时。2026-12-11 较早一次 `gpt-6.2-sol` Chat Completions 请求超时，后续使用本机私有配置再次请求成功，简单 Chat API 烟测返回 `OK`。当前 `backend/.env` 使用 OpenAI-compatible Provider 和 `gpt-6.2-sol`；密钥只保存在本机，不写入文档或仓库。此结果只验证 Chat API 连通性，尚未验收完整 Agent 业务链路或真实模型回答质量。Embedding 与 Reranker 仍无 ViteAgent 已验收的模型标识和协议，因此 Dense 检索和重排未启用。
- FastAPI 健康检查、会话、Run、SSE、档案、记录和趋势接口。
- 会话、消息、Run、健康记录的专用数据库持久化，以及记录写入确认和幂等校验。
- LangGraph 主图的输入规范化、紧急风险优先检查、意图路由、确认后写入和混合知识检索路由。多轮恢复支持追问和确认，中文文本相邻时区时间戳解析已修复。Run 元数据记录 State Schema 版本，恢复时兼容未标版本的旧 Run 与当前 v1，并拒绝未知版本；非兼容字段变更仍需显式迁移。追问上限仍需完善。
- 知识 Markdown 导入支持来源版本、内容哈希、父子 Chunk 和并发幂等。两份血压主题资料已导入 VitaAgent 专用 Schema。BM25 已通过单测和线上检索冒烟，向量模型未配置时明确使用关键词回退。
- 混合检索代码包含 BM25、pgvector Dense、RRF 与可选远程 Reranker。当前 Embedding 未配置，实际检索以关键词模式运行。回答流程可调用 Chat 模型从当前 Run Evidence 中选择原文摘录，并执行逐字引用校验；尚未实现并验收逐主张关联证据的结构化自由组织回答。Dense 向量召回和远程重排仍待服务配置与集成测试。
- Run 保存受控证据、引用、模式、模型追踪字段和有序事件。工具事件包含 Schema 校验并 JSON 规范化后的参数。`stream=true` 返回 HTTP 202，初始状态为 `QUEUED`，输入消息与 Run 原子持久化，由数据库队列 worker 执行。租约续期、过期重领、网络/超时/临时数据库故障的指数退避和随机抖动、三次尝试上限及取消终态已实现。SSE 支持 `Last-Event-ID` 重连；模型生成先完整解析和校验，再分片发出，尚无模型供应商逐 Token 流式 TTFT 测量。
- 新增单会话并发活动 Run 约束与数据库目标校验，避免误连非 `vitaagent` 数据库或 Schema。跨用户隔离测试覆盖会话、Run、SSE、档案、记录和趋势接口。Run 取消后阻止执行器覆盖终态。
- Agent 趋势查询会解析最近 7/30/90/180 天、上月、本月和今年等时间表达式，按当前用户范围查询，并在回答中给出时间范围、样本量和体重统计摘要。API 服务保留空范围以支持全部可用记录查询；趋势质量结果会标记缺少有效数值或单位的旧数据，并在单位一致且至少 4 个数值样本时按样本四分位距提示统计离群点，不据此作医学判断。
- LangGraph Postgres Checkpointer 使用 `vitaagent` Schema 的实际写入验证。Schema 中由检查点库管理的表已从业务 Alembic 差异检查中排除。
- 迁移已新增独立会话 `thread_id`，并保留 `conversation_id`、`run_id` 和 `trace_id` 的区分。
- 健康记录写入响应保留解析到的原始时区偏移；睡眠记录同时显示分钟数。数据库按 UTC 保存等价时刻。回归测试覆盖 `2026-12-11T07:00:00+08:00` 与 `420 分钟` 的用户响应。
- Run 页面刷新后会检查运行状态并重新订阅仍在执行的事件流；消息片段会按序累积。等待补充信息时 SSE 返回可恢复快照并正常结束，避免页面持续处于运行中。
- 截至 2026-12-11，最新后端验证为 31 项 pytest 通过、Ruff 检查通过；前端构建通过。评测 metadata、Golden 草稿与 JSON Schema 校验通过。30 条 mock pilot 全部执行，加入意图门禁后结构检查 18/30 通过、意图匹配 24/30，结果不代表真实模型质量。
- 线上数据库已迁移到 `0008_run_retry_backoff`。Alembic 差异检查无待迁移操作。知识资料重复导入返回 unchanged；线上关键词检索曾返回 2 条证据及来源引用，生成模式为可核验源文摘录。
- 线上异步 Run 冒烟确认 HTTP 202、`QUEUED` 初始状态、worker 完成、SSE 有序事件重放正常。另以真实应用生命周期停止并重启 worker，验证过期租约重领、第 2 次尝试、`run.recovered` 事件及最终完成。临时测试用户及其关联数据已删除。
- 可重试故障使用持久化指数退避和随机抖动，非重试故障直接失败。故障注入验证重试等待期间不会被 worker 领取，最多三次尝试后进入失败终态；`available_at` 已迁移到专用 Schema。新迁移后的线上队列与 SSE 冒烟再次通过。
- React 工作区支持对话、已确认档案读取、健康记录查看和新增、趋势查询与体重图表、Run Trace 事件与证据展示。刷新页面后会恢复会话并重新订阅仍在执行的 Run，等待补充信息时保留可继续的状态。

## 后续实现顺序

1. 继续验收真实 Chat 模型的 Agent 业务闭环和结构化、证据约束回答。Chat API 简单烟测已成功，但不能视为完整模型能力通过。之后确认 Embedding 上游及其数据处理条件，验证模型标识、向量维度和协议并执行 Dense/Hybrid 集成测试；只有检索对照证明有收益时再评估 Reranker。
2. LangGraph 多轮追问次数和状态版本兼容，补齐工具超时后的副作用状态查询与 Tool Trace。
3. 建立经专家复核的 Golden Dataset 并实现评测 Runner。Agent 设计文档指定 150 条，评测数据工作区规划指定 200 条，两份基线需在数据集定版时确认。
4. 增加 Trace 筛选和 SSE 实时连接，扩展趋势图表至多指标，并完善档案维护及记录修正/删除流程。
5. 接入生产身份认证与密钥轮换流程，完成真实部署和恢复演练，并按真实压测生成性能报告。

## 附件基线冲突

Agent 设计文档列出 150 条 Golden Dataset，数据工作区规划更新为 200 条，分类与拆分也有差异。目前各拆分文件为空，未创建占位案例或虚报覆盖率。评测数据集发布前应固定一套批准基线，并按该基线审核与验收。
