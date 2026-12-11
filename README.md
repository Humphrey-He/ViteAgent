# VitaAgent

VitaAgent 是一个面向个人健康信息管理与循证健康教育的多轮 Agent 原型。

当前仓库处于 V0.1 开发阶段：

- `backend`：FastAPI API、LangGraph 主图、PostgreSQL 持久化 Checkpoint、健康记录接口和可重放 SSE 事件流。
- `frontend`：Vite + React + TypeScript 对话、档案、记录、趋势和 Run Trace 工作区。
- `docker-compose.yml`：可选的本地 PostgreSQL/pgvector 和 Redis 依赖。
- `FEASIBILITY.md`：基于三份设计文档的可行性评估、范围决策和未实现项。
- `docs/PHASE_ROADMAP.md`：阶段目标、验收条件、当前完成状态和阶段复盘回填模板。

## 快速开始

### 1. 连接线上基础设施

项目使用 `D:\GO_Repo\主机配置与环境端口梳理.md` 中记录的 PostgreSQL/pgvector 与 Rudis 服务。它们仅绑定云主机回环地址，需要先建立 SSH 隧道：

```powershell
cd D:\Repo\ViteAgent
.\scripts\start-online-tunnels.ps1
```

保持该终端运行。隧道默认将本机 `127.0.0.1:15433` 转发到云端 PostgreSQL `127.0.0.1:5433`，将本机 `127.0.0.1:16379` 转发到云端 Redis 兼容服务 `127.0.0.1:6379`。项目凭据放在 `backend/.env`，不提交到仓库。

### 2. 启动后端

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
if (-not (Test-Path .env)) { Copy-Item ..\.env.example .env }
alembic -c alembic.ini upgrade head
uvicorn app.main:app --reload --port 8000
```

后端地址为 `http://localhost:8000`，接口文档为 `http://localhost:8000/docs`。

### 3. 启动前端

```powershell
cd frontend
npm install
npm run dev
```

前端地址为 `http://localhost:5173`。

## 当前开发状态

数据库迁移已应用到独立的 `vitaagent` 数据库和 Schema，应用使用低权限 `vitaagent_app` 角色。会话、消息、Run 与健康记录写入专用库，LangGraph Checkpoint 表也由运行时建立在同一专用 Schema 中。每个会话使用独立 `thread_id`，Run 与 Trace 各自使用独立 ID。

Agent 主图实现输入规范化、紧急风险规则、基础意图路由、确认后写入和知识检索。知识 Markdown 导入采用父子 Chunk、来源版本和内容哈希。关键词 BM25 与 PostgreSQL pgvector Dense 检索按 RRF 融合，并支持 OpenAI 兼容 Chat Completions 与可配置的远程 Rerank API。无模型配置时只展示注明为摘录的可验证源文，不声称是模型生成；引用受限于本次 Run 的检索证据。趋势 Agent 支持最近 7/30/90/180 天、自然月和自然年等时间范围，返回样本量、体重记录统计摘要、缺失数值/单位提示，并在同一受支持单位且样本数不少于 4 时标记样本四分位距离群点供核对。`stream=true` 以 HTTP 202 接受请求，Run 输入消息和 `QUEUED` 状态先持久化，再由应用生命周期内的 worker 领取。worker 以数据库租约续期，进程中断后租约过期可重新领取。网络、超时和数据库临时故障采用最多三次的指数退避重试，非重试错误直接失败。SSE 通过数据库事件序号推送状态、检索证据、工具调用、经校验的回答片段和终态，并支持 `Last-Event-ID` 断点重放。工具事件 `tool.started`、`tool.completed` 和 `tool.failed` 包含 `tool_name` 与按输入 Schema 验证、JSON 规范化后的 `arguments`；失败事件另含 `error_code`。Run Trace 元数据包含模型提供方和模型名、Embedding/Reranker 名称、索引版本、检索与生成模式、证据状态、prompt 版本、token usage、warnings、claims、风险标签和安全决策。模型输出先完成结构与引用校验，再分片推送，当前没有声称提供模型供应商的逐 token TTFT 流。认证提供商、端到端真实模型验收和完整评测仍待完成。

可将经来源和许可审核的 Markdown 知识文件导入专用知识库：

```powershell
cd backend
.\.venv\Scripts\python.exe -m app.knowledge.ingestion knowledge\blood-pressure-basics.md
```

Dense 检索要求知识向量由当前配置的 Embedding 模型生成。Embeddings 不可用时，检索会回退到关键词模式并在 Run 元数据中标识。远程重排接口按 `/rerank` 的请求与 `results[index, relevance_score]` 响应约定配置。

健康相关内容仅用于信息管理和一般健康教育，不提供诊断、处方或紧急医疗替代服务。
