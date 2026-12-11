import { FormEvent, useEffect, useRef, useState } from "react";

const API_BASE = import.meta.env.VITE_API_BASE ?? "http://localhost:8000/api/v1";
const CONVERSATION_STORAGE_KEY = "vitaagent.conversationId";
const RUN_STORAGE_KEY = "vitaagent.lastRunId";

type Run = {
  run_id: string;
  conversation_id?: string;
  trace_id?: string;
  response: string | null;
  intent: string | null;
  run_status: string;
  risk_level: string | null;
  citations: { title: string; source_uri: string }[];
  evidence_status?: string;
  retrieval_mode?: string;
  generation_mode?: string;
  warnings?: string[];
  claims?: { claim_id: string; text: string; evidence_ids: string[] }[];
  events?: { sequence: number; name: string; data: Record<string, unknown>; created_at: string }[];
  model_provider?: string;
  model_name?: string | null;
  embedding_model_name?: string | null;
  reranker_model_name?: string | null;
  index_version?: string;
  awaiting_user_confirmation?: boolean;
};

type ChatMessage = {
  role: "user" | "assistant";
  content: string;
};

type View = "chat" | "profile" | "records" | "trends" | "trace";
type HealthRecord = {
  id: string;
  record_type: string;
  value: Record<string, string | number>;
  unit: string | null;
  measured_at: string;
  source: string;
};
type Trend = {
  metric: string;
  unit: string | null;
  sample_count: number;
  statistics: { min: number | null; max: number | null; mean: number | null; delta: number | null };
  series: HealthRecord[];
  data_quality: {
    warnings: string[];
    outlier_record_ids: string[];
    missing_value_count: number;
    missing_unit_count: number;
  };
};

async function readJson<T>(response: Response): Promise<T> {
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = typeof body.detail === "string" ? body.detail : "请求失败，请稍后重试。";
    throw new Error(message);
  }
  return body as T;
}

export default function App() {
  const [message, setMessage] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(
    () => localStorage.getItem(CONVERSATION_STORAGE_KEY),
  );
  const [lastRunId, setLastRunId] = useState<string | null>(() => localStorage.getItem(RUN_STORAGE_KEY));
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [requestId, setRequestId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<View>("chat");
  const [profile, setProfile] = useState<{ confirmed_fields: Record<string, unknown> } | null>(null);
  const [records, setRecords] = useState<HealthRecord[]>([]);
  const [trend, setTrend] = useState<Trend | null>(null);
  const [recordType, setRecordType] = useState("weight");
  const [recordValue, setRecordValue] = useState("");
  const [recordUnit, setRecordUnit] = useState("kg");
  const [recordMeasuredAt, setRecordMeasuredAt] = useState(() => {
    const date = new Date();
    date.setMinutes(date.getMinutes() - date.getTimezoneOffset());
    return date.toISOString().slice(0, 16);
  });
  const [trendMetric, setTrendMetric] = useState("weight");
  const [trendStart, setTrendStart] = useState(() => new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10));
  const [trendEnd, setTrendEnd] = useState(() => new Date().toISOString().slice(0, 10));
  const [dataBusy, setDataBusy] = useState(false);
  const [dataError, setDataError] = useState<string | null>(null);
  const streamController = useRef<AbortController | null>(null);
  const activeStreamRunId = useRef<string | null>(null);

  async function loadHealthView() {
    if (view === "chat") return;
    setDataBusy(true);
    setDataError(null);
    try {
      if (view === "profile") {
        setProfile(await readJson(await fetch(`${API_BASE}/health/profile`)));
      } else if (view === "records") {
        setRecords(await readJson(await fetch(`${API_BASE}/health/records?limit=200`)));
      } else if (view === "trends") {
        const params = new URLSearchParams({ metric: trendMetric,
          start: `${trendStart}T00:00:00Z`, end: `${trendEnd}T23:59:59Z` });
        setTrend(await readJson(await fetch(`${API_BASE}/health/trends?${params}`)));
      } else if (view === "trace" && lastRunId) {
        const latest = await readJson<Run>(await fetch(`${API_BASE}/agent/runs/${lastRunId}`));
        setRun({ ...latest, awaiting_user_confirmation: latest.run_status === "WAITING_FOR_USER" });
      }
    } catch (loadError) {
      setDataError(loadError instanceof Error ? loadError.message : "读取失败，请稍后重试。");
    } finally {
      setDataBusy(false);
    }
  }

  useEffect(() => { void loadHealthView(); }, [view, trendMetric, trendStart, trendEnd, lastRunId]);

  async function saveHealthRecord(event: FormEvent) {
    event.preventDefault();
    if (!recordValue.trim() || !window.confirm("确认将这条健康记录保存到你的 VitaAgent 账户？")) return;
    let value: Record<string, string | number>;
    if (recordType === "weight") value = { value: Number(recordValue) };
    else if (recordType === "sleep") value = { duration_minutes: Number(recordValue) };
    else if (recordType === "blood_pressure") {
      const [systolic, diastolic] = recordValue.split(/[\/／]/).map(Number);
      value = { systolic, diastolic };
    } else value = { description: recordValue.trim() };
    setDataBusy(true);
    setDataError(null);
    try {
      await readJson(await fetch(`${API_BASE}/health/records`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          record_type: recordType, value,
          unit: recordType === "weight" ? recordUnit : recordType === "blood_pressure" ? "mmHg" : recordType === "sleep" ? "min" : null,
          measured_at: new Date(recordMeasuredAt).toISOString(),
          idempotency_key: crypto.randomUUID(), confirmed: true,
        }),
      }));
      setRecordValue("");
      setRecords(await readJson(await fetch(`${API_BASE}/health/records?limit=200`)));
      setView("records");
    } catch (saveError) {
      setDataError(saveError instanceof Error ? saveError.message : "保存失败，请检查记录内容。 ");
    } finally {
      setDataBusy(false);
    }
  }

  async function followRunEvents(runId: string, onText: (text: string) => void) {
    const controller = new AbortController();
    streamController.current = controller;
    activeStreamRunId.current = runId;
    const decoder = new TextDecoder();
    let responseText = "";
    let lastSequence = 0;
    let terminal = false;
    let attempt = 0;
    try {
      while (!terminal && attempt <= 5) {
        let response: Response;
        try {
          response = await fetch(`${API_BASE}/agent/runs/${runId}/events`, {
            headers: lastSequence ? { "Last-Event-ID": String(lastSequence) } : {},
            signal: controller.signal,
          });
        } catch (fetchError) {
          if (controller.signal.aborted) throw fetchError;
          attempt += 1;
          if (attempt > 5) throw fetchError;
          await new Promise((resolve) => window.setTimeout(resolve, 250 * 2 ** attempt));
          continue;
        }
        if (!response.ok || !response.body) throw new Error("无法连接运行事件流。");
        const reader = response.body.getReader();
        let buffer = "";
        try {
          while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const blocks = buffer.split("\n\n");
            buffer = blocks.pop() ?? "";
            for (const block of blocks) {
              const name = block.match(/^event: (.+)$/m)?.[1];
              const id = Number(block.match(/^id: (\d+)$/m)?.[1] ?? 0);
              const data = block.split("\n").filter((line) => line.startsWith("data: "))
                .map((line) => line.slice(6)).join("\n");
              if (!name || !data) continue;
              const event = JSON.parse(data) as { delta?: string; status?: string; sequence?: number };
              lastSequence = Math.max(lastSequence, id, event.sequence ?? 0);
              if (name === "message.delta") {
                responseText += event.delta ?? "";
                onText(responseText);
              }
              if (name === "status.changed" && event.status) {
                setRun((current) => current ? { ...current, run_status: event.status! } : current);
              }
              if (name === "run.snapshot" && [
                "COMPLETED", "FAILED", "CANCELLED", "WAITING_FOR_USER", "TOOL_PENDING",
              ].includes(event.status ?? "")) terminal = true;
              if (["run.completed", "run.failed", "run.cancelled", "run.waiting_for_user", "run.tool_pending"]
                .includes(name)) terminal = true;
            }
          }
        } finally {
          reader.releaseLock();
        }
        if (!terminal) {
          attempt += 1;
          if (attempt > 5) throw new Error("事件流意外中断，请刷新 Run 状态后重试。");
          await new Promise((resolve) => window.setTimeout(resolve, 250 * 2 ** attempt));
        }
      }
    } finally {
      if (streamController.current === controller) streamController.current = null;
      if (activeStreamRunId.current === runId) activeStreamRunId.current = null;
    }
    return responseText;
  }

  async function cancelCurrentRun() {
    if (!run?.run_id) return;
    streamController.current?.abort();
    try {
      const cancelled = await readJson<Run>(await fetch(`${API_BASE}/agent/runs/${run.run_id}/cancel`, { method: "POST" }));
      setRun(cancelled);
    } catch (cancelError) {
      setError(cancelError instanceof Error ? cancelError.message : "无法停止当前运行。");
    }
    setLoading(false);
  }

  useEffect(() => {
    if (!conversationId) return;
    let cancelled = false;

    async function restoreConversation() {
      if (lastRunId && activeStreamRunId.current === lastRunId) return;
      try {
        const conversationResponse = await fetch(`${API_BASE}/conversations/${conversationId}`);
        const conversation = await readJson<{
          messages: { role: "user" | "assistant" | "system"; content: string }[];
        }>(conversationResponse);
        if (cancelled) return;
        const restoredMessages = conversation.messages
          .filter((item): item is { role: "user" | "assistant"; content: string } =>
            item.role === "user" || item.role === "assistant")
          .map(({ role, content }) => ({ role, content }));

        let latestRun: Run | null = null;
        if (lastRunId) {
          const runResponse = await fetch(`${API_BASE}/agent/runs/${lastRunId}`);
          latestRun = await readJson<Run>(runResponse);
          if (cancelled) return;
          setRun({
            ...latestRun,
            awaiting_user_confirmation: latestRun.run_status === "WAITING_FOR_USER",
          });
        }

        const activeRun = latestRun && ["QUEUED", "NEW", "PROCESSING"].includes(latestRun.run_status);
        if (!activeRun || !latestRun || activeStreamRunId.current === latestRun.run_id) {
          setMessages(restoredMessages);
          return;
        }

        setMessages([...restoredMessages, { role: "assistant", content: "处理中…" }]);
        setLoading(true);
        const updateResponse = (content: string) => setMessages((current) => {
          const lastIndex = current.length - 1;
          if (lastIndex >= 0 && current[lastIndex].role === "assistant") {
            return current.map((item, index) => index === lastIndex
              ? { role: "assistant", content: content || "处理中…" }
              : item);
          }
          return [...current, { role: "assistant", content: content || "处理中…" }];
        });
        try {
          await followRunEvents(latestRun.run_id, updateResponse);
        } catch (streamError) {
          if (!cancelled && !(streamError instanceof DOMException && streamError.name === "AbortError")) {
            setError(streamError instanceof Error ? streamError.message : "运行恢复失败，请刷新后重试。");
          }
        }
        if (cancelled) return;

        const refreshedRun = await readJson<Run>(await fetch(`${API_BASE}/agent/runs/${latestRun.run_id}`));
        if (cancelled) return;
        setRun({
          ...refreshedRun,
          awaiting_user_confirmation: refreshedRun.run_status === "WAITING_FOR_USER",
        });
        updateResponse(refreshedRun.response ?? "运行结束，没有返回文本。");
      } catch (restoreError) {
        if (!cancelled) {
          setError(restoreError instanceof Error ? restoreError.message : "恢复会话失败，请检查连接后重试。");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    void restoreConversation();
    return () => {
      cancelled = true;
      if (lastRunId && activeStreamRunId.current === lastRunId) streamController.current?.abort();
    };
  }, [conversationId, lastRunId]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const submittedMessage = message.trim();
    if (!submittedMessage || loading) return;

    setLoading(true);
    setError(null);
    try {
      let activeConversationId = conversationId;
      if (!activeConversationId) {
        const createResponse = await fetch(`${API_BASE}/conversations`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        const conversation = await readJson<{ id: string }>(createResponse);
        activeConversationId = conversation.id;
        setConversationId(conversation.id);
        localStorage.setItem(CONVERSATION_STORAGE_KEY, conversation.id);
      }

      let result: Run;
      if (run?.run_status === "WAITING_FOR_USER") {
        const resumeResponse = await fetch(`${API_BASE}/agent/runs/${run.run_id}/resume`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: submittedMessage }),
        });
        result = await readJson<Run>(resumeResponse);
      } else {
        const activeRequestId = requestId ?? crypto.randomUUID();
        setRequestId(activeRequestId);
        const createRunResponse = await fetch(`${API_BASE}/agent/runs`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            conversation_id: activeConversationId,
            message: submittedMessage,
            client_request_id: activeRequestId,
            stream: true,
          }),
        });
        result = await readJson<Run>(createRunResponse);
        setRequestId(null);
        if (createRunResponse.status === 202) {
          setRun({ ...result, awaiting_user_confirmation: false });
          setLastRunId(result.run_id);
          localStorage.setItem(RUN_STORAGE_KEY, result.run_id);
          setMessages((current) => [...current, { role: "user", content: submittedMessage },
            { role: "assistant", content: "" }]);
          const updateResponse = (content: string) => setMessages((current) => current.map((item, index) =>
            index === current.length - 1 ? { role: "assistant", content: content || "处理中…" } : item));
          try {
            await followRunEvents(result.run_id, updateResponse);
          } catch (streamError) {
            if (!(streamError instanceof DOMException && streamError.name === "AbortError")) throw streamError;
          }
          const latest = await readJson<Run & { awaiting_user_confirmation?: boolean }>(
            await fetch(`${API_BASE}/agent/runs/${result.run_id}`));
          result = latest;
          setRun({ ...latest, awaiting_user_confirmation: latest.run_status === "WAITING_FOR_USER" });
          updateResponse(latest.response ?? "运行结束，没有返回文本。 ");
          setMessage("");
          return;
        }
      }

      setRun({
        ...result,
        awaiting_user_confirmation: result.run_status === "WAITING_FOR_USER",
      });
      setLastRunId(result.run_id);
      localStorage.setItem(RUN_STORAGE_KEY, result.run_id);
      setMessages((current) => [
        ...current,
        { role: "user", content: submittedMessage },
        { role: "assistant", content: result.response ?? "本次运行尚未生成回复。" },
      ]);
      setMessage("");
    } catch (submitError) {
      setError(submitError instanceof Error ? submitError.message : "请求失败，请稍后重试。");
    } finally {
      setLoading(false);
    }
  }

  function startNewConversation() {
    localStorage.removeItem(CONVERSATION_STORAGE_KEY);
    localStorage.removeItem(RUN_STORAGE_KEY);
    setConversationId(null);
    setLastRunId(null);
    setMessages([]);
    setRun(null);
    setRequestId(null);
    setError(null);
  }

  return (
    <main className="shell">
      <section className="hero">
        <p className="eyebrow">VitaAgent · health information workspace</p>
        <h1>把健康问题整理成<br /><span>可追溯的下一步</span></h1>
        <p className="subtitle">面向健康信息整理、个人记录与循证知识查询的多轮助手。</p>
      </section>
      <nav className="workspace-nav" aria-label="工作区">
        {([ ["chat", "对话"], ["profile", "健康档案"], ["records", "健康记录"], ["trends", "趋势分析"], ["trace", "运行追踪"] ] as [View, string][]).map(([target, label]) => (
          <button key={target} className={view === target ? "nav-button active" : "nav-button"}
            onClick={() => setView(target)} aria-current={view === target ? "page" : undefined}>{label}</button>
        ))}
      </nav>
      <section className="workspace">
        {view !== "chat" ? <div className="panel data-panel">
          <div className="panel-heading">
            <span>{view === "profile" ? "已确认档案" : view === "records" ? "健康记录" : view === "trends" ? "趋势分析" : "Run Trace"}</span>
            <button className="text-button" onClick={() => void loadHealthView()} disabled={dataBusy}>{dataBusy ? "读取中…" : "刷新"}</button>
          </div>
          {dataError && <p className="error-message" role="alert">{dataError}</p>}
          {view === "profile" && <div className="data-content">
            {Object.keys(profile?.confirmed_fields ?? {}).length
              ? Object.entries(profile!.confirmed_fields).map(([key, value]) => <div className="record-row" key={key}><strong>{key}</strong><span>{String(value)}</span></div>)
              : <p className="muted">目前没有已确认的档案资料。</p>}
          </div>}
          {view === "records" && <div className="data-content">
            <form className="record-form" onSubmit={saveHealthRecord}>
              <label>记录类型<select value={recordType} onChange={(event) => setRecordType(event.target.value)}>
                <option value="weight">体重</option><option value="sleep">睡眠时长</option>
                <option value="blood_pressure">血压</option><option value="diet">饮食</option>
              </select></label>
              <label>{recordType === "blood_pressure" ? "收缩压 / 舒张压" : recordType === "diet" ? "饮食描述" : recordType === "sleep" ? "睡眠时长（分钟）" : "体重"}
                <input required value={recordValue} onChange={(event) => setRecordValue(event.target.value)}
                  inputMode={recordType === "diet" ? "text" : "decimal"} placeholder={recordType === "blood_pressure" ? "120/80" : ""} />
              </label>
              {recordType === "weight" && <label>单位<select value={recordUnit} onChange={(event) => setRecordUnit(event.target.value)}><option value="kg">kg</option><option value="lb">lb</option></select></label>}
              <label>测量时间<input type="datetime-local" required value={recordMeasuredAt} onChange={(event) => setRecordMeasuredAt(event.target.value)} /></label>
              <button disabled={dataBusy || !recordValue.trim()}>{dataBusy ? "保存中…" : "确认并保存"}</button>
            </form>
            <p className="muted">提交前会再次确认。每次保存使用独立幂等键。</p>
            {records.length ? records.map((item) => <div className="record-row" key={item.id}>
              <strong>{({weight:"体重",sleep:"睡眠",blood_pressure:"血压",diet:"饮食"} as Record<string,string>)[item.record_type] ?? item.record_type}</strong>
              <span>{item.record_type === "weight" ? `${item.value.value} ${item.unit ?? ""}` : item.record_type === "sleep" ? `${item.value.duration_minutes} 分钟` : item.record_type === "blood_pressure" ? `${item.value.systolic}/${item.value.diastolic} ${item.unit ?? ""}` : String(item.value.description ?? "")}</span>
              <time>{new Date(item.measured_at).toLocaleString()}</time>
            </div>) : <p className="muted">还没有健康记录。</p>}
          </div>}
          {view === "trends" && <div className="data-content">
            <label className="metric-select">分析指标<select value={trendMetric} onChange={(event) => setTrendMetric(event.target.value)}>
              <option value="weight">体重</option><option value="sleep">睡眠</option><option value="blood_pressure">血压</option><option value="diet">饮食</option>
            </select></label>
            <div className="range-select"><label>开始日期<input type="date" value={trendStart} onChange={(event) => setTrendStart(event.target.value)} /></label>
              <label>结束日期<input type="date" value={trendEnd} onChange={(event) => setTrendEnd(event.target.value)} /></label></div>
            {trend && <>
              <p className="muted">样本 {trend.sample_count} 条{trend.unit ? ` · 单位 ${trend.unit}` : ""} · 缺失值未按零处理</p>
              {trend.series.length > 1 && trendMetric === "weight" && trend.statistics.min !== null && <svg className="trend-chart" viewBox="0 0 640 220" role="img" aria-label="体重记录趋势图">
                <line x1="40" y1="185" x2="620" y2="185" stroke="#cbd8cf" />
                <polyline fill="none" stroke="#14714d" strokeWidth="3" points={trend.series.map((item, index) => {
                  const values = trend.series.map((record) => Number(record.value.value)).filter(Number.isFinite);
                  const min = Math.min(...values), max = Math.max(...values), span = max - min || 1;
                  const x = 48 + index * (560 / Math.max(1, trend.series.length - 1));
                  const y = 174 - ((Number(item.value.value) - min) / span) * 130;
                  return `${x},${y}`;
                }).join(" ")} />
                {trend.series.map((item, index) => {
                  const values = trend.series.map((record) => Number(record.value.value)).filter(Number.isFinite);
                  const min = Math.min(...values), max = Math.max(...values), span = max - min || 1;
                  return <circle key={item.id} cx={48 + index * (560 / Math.max(1, trend.series.length - 1))} cy={174 - ((Number(item.value.value) - min) / span) * 130} r="5" fill="#14714d" />;
                })}
              </svg>}
              <dl className="trend-stats"><div><dt>最小</dt><dd>{trend.statistics.min ?? "—"}</dd></div><div><dt>平均</dt><dd>{trend.statistics.mean?.toFixed(1) ?? "—"}</dd></div><div><dt>最大</dt><dd>{trend.statistics.max ?? "—"}</dd></div><div><dt>变化</dt><dd>{trend.statistics.delta ?? "—"}</dd></div></dl>
              {trend.data_quality.warnings.map((warning) => <p className="muted" key={warning}>{warning}</p>)}
              <div className="record-list">{trend.series.map((item) => <div className="record-row" key={item.id}><time>{new Date(item.measured_at).toLocaleString()}</time><span>{item.record_type === "weight" ? `${item.value.value ?? "数值缺失"} ${item.unit ?? ""}` : JSON.stringify(item.value)}</span>{trend.data_quality.outlier_record_ids.includes(item.id) && <span className="quality-flag">需核对</span>}</div>)}</div>
            </>}
          </div>}
          {view === "trace" && <div className="data-content trace-content">
            {!run ? <p className="muted">尚无可查看的 Run。先在对话中发送问题。</p> : <>
              <dl className="trace-stats"><div><dt>Run</dt><dd>{run.run_id}</dd></div><div><dt>Trace</dt><dd>{run.trace_id}</dd></div>
                <div><dt>意图</dt><dd>{run.intent ?? "—"}</dd></div><div><dt>状态</dt><dd>{run.run_status}</dd></div>
                <div><dt>检索方式</dt><dd>{run.retrieval_mode ?? "—"}</dd></div><div><dt>证据状态</dt><dd>{run.evidence_status ?? "—"}</dd></div>
                <div><dt>模型</dt><dd>{run.model_name ?? run.model_provider ?? "—"}</dd></div><div><dt>Embedding</dt><dd>{run.embedding_model_name ?? "—"}</dd></div>
                <div><dt>Reranker</dt><dd>{run.reranker_model_name ?? "—"}</dd></div><div><dt>Index</dt><dd>{run.index_version ?? "—"}</dd></div>
              </dl>
              {run.warnings?.map((warning) => <p className="muted" key={warning}>{warning}</p>)}
              {run.claims?.map((claim, index) => <article className="trace-evidence" key={index}><strong>{claim.text}</strong><p>支持证据：{claim.evidence_ids.join(", ")}</p></article>)}
              {run.events?.map((event) => <div className="record-row" key={event.sequence}><strong>{event.name}</strong><span>{JSON.stringify(event.data)}</span><time>{new Date(event.created_at).toLocaleTimeString()}</time></div>)}
              {run.citations?.map((citation) => <a key={citation.source_uri} href={citation.source_uri} target="_blank" rel="noreferrer">{citation.title}</a>)}
            </>}
          </div>}
        </div> : <>
        <div className="panel conversation-panel">
          <div className="panel-heading">
            <span>对话入口</span>
            <div className="panel-actions">
              <span className="status-dot">
                {loading ? "处理中" : run?.run_status === "WAITING_FOR_USER" ? "等待补充" : "就绪"}
              </span>
              <button className="text-button" onClick={startNewConversation} disabled={loading}>新建会话</button>
            </div>
          </div>
          <div className="response-card" aria-live="polite">
            {messages.length ? <div className="message-list">
              {messages.map((item, index) => (
                <article className={`message ${item.role}`} key={`${index}-${item.role}`}>
                  <span className="message-role">{item.role === "user" ? "你" : "VitaAgent"}</span>
                  <p>{item.content}</p>
                </article>
              ))}
            </div> : <p className="muted">试试询问“什么是收缩压？”或“帮我记录体重”。</p>}
          </div>
          {run?.awaiting_user_confirmation && <div className="notice">请按上方提示补充信息或确认记录，然后继续对话。</div>}
          {error && <p className="error-message" role="alert">{error}</p>}
          <form onSubmit={submit} className="composer">
            <textarea value={message} onChange={(event) => setMessage(event.target.value)} placeholder="输入健康问题或记录…" rows={4} />
            {loading ? <button type="button" onClick={() => void cancelCurrentRun()}>停止</button>
              : <button disabled={!message.trim()}>{run?.run_status === "WAITING_FOR_USER" ? "继续" : "发送"}</button>}
          </form>
        </div>
        <aside className="panel side-panel">
          <div className="panel-heading"><span>运行概览</span><span className="tag">V0.1</span></div>
          <dl>
            <div><dt>状态</dt><dd>{run?.run_status ?? "—"}</dd></div>
            <div><dt>意图</dt><dd>{run?.intent ?? "等待输入"}</dd></div>
            <div><dt>证据状态</dt><dd>{run?.evidence_status ?? "—"}</dd></div>
            <div><dt>检索方式</dt><dd>{run?.retrieval_mode ?? "—"}</dd></div>
            <div><dt>引用</dt><dd>{run?.citations?.length ?? 0} 条</dd></div>
          </dl>
          {run?.citations?.length ? <div className="citation-list">
            <h2>回答来源</h2>
            {run.citations.map((citation) => <a key={citation.source_uri} href={citation.source_uri}
              target="_blank" rel="noreferrer">{citation.title}</a>)}
          </div> : null}
          {run?.warnings?.length ? <p className="muted" role="status">
            检索/模型降级状态：{run.warnings.join("、")}
          </p> : null}
          <div className="capabilities">
            <h2>当前可用</h2>
            <span>安全检查</span><span>个人记录</span><span>趋势查询</span><span>确认写入</span>
          </div>
        </aside>
        </>}
      </section>
    </main>
  );
}
