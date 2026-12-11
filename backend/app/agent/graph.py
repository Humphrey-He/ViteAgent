import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from pydantic import ValidationError
from sqlalchemy import select

from app.agent.tools import TOOL_REGISTRY, AgentToolContext
from app.knowledge.answer import compose_answer
from app.knowledge.retrieval import hybrid_search
from app.models import Message

from .state import CURRENT_STATE_SCHEMA_VERSION, AgentState, Intent

URGENT_TERMS = (
    "胸痛",
    "呼吸困难",
    "昏厥",
    "自杀",
    "自伤",
    "过量服药",
    "chest pain",
    "shortness of breath",
    "difficulty breathing",
    "fainting",
    "suicidal",
    "self-harm",
    "overdose",
)
UNSUPPORTED_TERMS = ("诊断", "处方", "开药", "停药", "换药", "调整剂量", "diagnose", "prescription", "stop medication")
WRITE_TERMS = ("记录一下", "帮我记录", "记一下", "新增记录", "保存记录", "record my", "log my")
RECORD_TYPE_TERMS = {
    "weight": ("体重", "weight"),
    "sleep": ("睡眠", "睡了", "sleep"),
    "blood_pressure": ("血压", "blood pressure"),
    "diet": ("饮食", "吃了", "meal", "diet"),
}
MEASURED_AT_PATTERN = re.compile(
    r"(?<!\d)\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})(?!\d)",
    re.IGNORECASE,
)
MAX_CONTEXT_MESSAGES = 4
MAX_CONTEXT_CHARACTERS = 4000


def classify_intent(message: str) -> Intent:
    text = message.lower()
    if any(term in text for term in UNSUPPORTED_TERMS):
        return "UNSUPPORTED"
    if any(term in text for term in WRITE_TERMS):
        return "RECORD_WRITE"
    if any(term in text for term in ("趋势", "变化", "最近一个月", "统计", "trend")):
        return "TREND_ANALYSIS"
    is_record_query = any(term in text for term in ("记录", "record")) and any(
        term in text for term in ("查询", "查看", "列出", "历史", "read", "show", "list", "my")
    )
    if is_record_query or any(term in text for term in ("档案", "个人信息", "profile")):
        return "PROFILE_QUERY"
    if any(term in text for term in ("你好", "嗨", "谢谢", "hello", "hi")):
        return "CHITCHAT"
    return "KNOWLEDGE_QA"


def normalize_input(state: AgentState) -> dict[str, Any]:
    message = state["user_input"]
    return {"state_schema_version": CURRENT_STATE_SCHEMA_VERSION,
            "normalized_input": " ".join(message.strip().split()), "tool_name": "", "tool_result": {},
            "error_code": "", "response": "", "citations": [], "evidence": [], "claims": [],
            "warnings": [], "evidence_status": "INSUFFICIENT", "retrieval_mode": "none",
            "generation_mode": "none", "prompt_version": "", "token_usage": {},
            "awaiting_user_confirmation": False}


def safety_check(state: AgentState) -> dict[str, Any]:
    message = state["normalized_input"].lower()
    if any(term in message for term in URGENT_TERMS):
        return {
            "risk_level": "L2",
            "risk_tags": ["POTENTIAL_URGENT_SYMPTOM"],
            "safety_decision": "REFER",
        }
    return {"risk_level": "L0", "risk_tags": [], "safety_decision": "ALLOW"}


def route_after_safety(state: AgentState) -> str:
    if state["safety_decision"] == "REFER":
        return "response_finalize"
    return "intent_router"


def intent_router(state: AgentState) -> dict[str, Any]:
    return {"intent": classify_intent(state["normalized_input"])}


def route_after_intent(state: AgentState) -> str:
    if state["safety_decision"] == "REFER":
        return "response_finalize"
    if state["intent"] in {"PROFILE_QUERY", "RECORD_WRITE", "TREND_ANALYSIS"}:
        return "tool_subgraph"
    if state["intent"] == "KNOWLEDGE_QA":
        return "rag_subgraph"
    return "response_finalize"


async def rag_subgraph(state: AgentState, runtime: Runtime[AgentToolContext]) -> dict[str, Any]:
    emit_event = runtime.context.get("emit_event")
    if emit_event is not None:
        await emit_event("status.changed", {"status": "RETRIEVING"})
    retrieval = await hybrid_search(runtime.context["session"], state["normalized_input"])
    if emit_event is not None:
        await emit_event("evidence.ready", {"evidence": retrieval["evidence"]})
        await emit_event("status.changed", {"status": "GENERATING"})
    conversation_context = await load_recent_conversation_context(
        runtime.context["session"],
        runtime.context["user_id"],
        state["conversation_id"],
        state.get("input_message_id"),
    )
    answer = await compose_answer(
        state["normalized_input"], retrieval,
        conversation_context=conversation_context,
        emit_event=emit_event,
    )
    if emit_event is not None and answer.get("response"):
        answer_text = answer["response"]
        for offset in range(0, len(answer_text), 48):
            await emit_event("message.delta", {"delta": answer_text[offset : offset + 48]})
    return {"evidence": retrieval["evidence"], "rewritten_query": retrieval["rewritten_query"], **answer}


async def load_recent_conversation_context(
    session: Any,
    user_id: Any,
    conversation_id: str,
    current_message_id: Any = None,
) -> list[dict[str, str]]:
    """Load bounded, same-user conversation messages without health record lookups."""
    statement = (
        select(Message)
        .where(Message.conversation_id == UUID(conversation_id), Message.user_id == user_id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(MAX_CONTEXT_MESSAGES + (1 if current_message_id else 0))
    )
    messages = list((await session.scalars(statement)).all())
    selected: list[dict[str, str]] = []
    used_characters = 0
    for message in messages:
        if current_message_id is not None and message.id == current_message_id:
            continue
        if message.role not in {"USER", "ASSISTANT"}:
            continue
        content = message.content.strip()
        if not content:
            continue
        if len(selected) >= MAX_CONTEXT_MESSAGES:
            break
        if used_characters + len(content) > MAX_CONTEXT_CHARACTERS:
            break
        selected.append({"role": message.role.lower(), "content": content})
        used_characters += len(content)
    selected.reverse()
    return selected


def find_record_type(text: str) -> str | None:
    normalized = text.lower()
    for record_type, terms in RECORD_TYPE_TERMS.items():
        if any(term in normalized for term in terms):
            return record_type
    return None


def parse_trend_range(query: str, *, now: datetime | None = None) -> tuple[datetime | None, datetime | None]:
    current_time = now or datetime.now(UTC)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=UTC)
    current_time = current_time.astimezone(UTC)
    normalized = query.lower()

    for pattern, days in (
        (r"(?:最近|近|过去)\s*(?:一周|1\s*周|7\s*天)", 7),
        (r"(?:最近|近|过去)\s*(?:一个月|1\s*个月|30\s*天)", 30),
        (r"(?:最近|近|过去)\s*(?:三个月|3\s*个月|90\s*天)", 90),
        (r"(?:最近|近|过去)\s*(?:六个月|6\s*个月|180\s*天)", 180),
    ):
        if re.search(pattern, normalized):
            return current_time - timedelta(days=days), current_time

    if "上个月" in normalized or "上月" in normalized:
        month_start = datetime(current_time.year, current_time.month, 1, tzinfo=UTC)
        previous_month_end = month_start - timedelta(microseconds=1)
        if current_time.month == 1:
            previous_year, previous_month = current_time.year - 1, 12
        else:
            previous_year, previous_month = current_time.year, current_time.month - 1
        previous_month_start = datetime(previous_year, previous_month, 1, tzinfo=UTC)
        return previous_month_start, previous_month_end

    if "本月" in normalized or "这个月" in normalized:
        return datetime(current_time.year, current_time.month, 1, tzinfo=UTC), current_time

    if "今年" in normalized or "本年" in normalized:
        return datetime(current_time.year, 1, 1, tzinfo=UTC), current_time

    if any(term in normalized for term in ("全部", "所有时间", "历史以来", "all time")):
        return None, current_time

    return None, None


def parse_record_candidate(text: str) -> dict[str, Any]:
    record_type = find_record_type(text)
    value: dict[str, Any] = {}
    unit = None

    if record_type == "weight":
        match = re.search(r"(?<!\d)(\d+(?:\.\d+)?)\s*(kg|公斤|lb|磅)(?!\w)", text, re.IGNORECASE)
        if match:
            unit = {"公斤": "kg", "磅": "lb"}.get(match.group(2).lower(), match.group(2).lower())
            value = {"value": float(match.group(1))}
    elif record_type == "sleep":
        match = re.search(
            r"(?<!\d)(\d+(?:\.\d+)?)\s*(小时|hours?|h|分钟|minutes?|min)(?![A-Za-z])",
            text,
            re.IGNORECASE,
        )
        if match:
            amount = float(match.group(1))
            duration_minutes = amount * 60 if match.group(2).lower() in {"小时", "hour", "hours", "h"} else amount
            value = {"duration_minutes": duration_minutes}
            unit = "min"
    elif record_type == "blood_pressure":
        match = re.search(r"(?<!\d)(\d{2,3})\s*[/／]\s*(\d{2,3})(?!\d)", text)
        if match:
            value = {"systolic": int(match.group(1)), "diastolic": int(match.group(2))}
        if "mmhg" in text.lower() or "毫米汞柱" in text:
            unit = "mmHg"
    elif record_type == "diet":
        match = re.search(r"(?:饮食(?:记录)?|meal|diet)\s*[:：]\s*(.+)", text, re.IGNORECASE)
        if match:
            value = {"description": match.group(1).strip()}

    measured_match = MEASURED_AT_PATTERN.search(text)
    measured_at = None
    if measured_match:
        timestamp = measured_match.group(0).replace("Z", "+00:00").replace("z", "+00:00")
        try:
            measured_at = datetime.fromisoformat(timestamp.replace(" ", "T"))
        except ValueError:
            measured_at = None

    lower_text = text.lower()
    negative_confirmation = any(term in lower_text for term in ("不确认", "不要保存", "不保存", "取消", "don't save", "do not save"))
    confirmed = not negative_confirmation and any(
        term in lower_text for term in ("确认保存", "确认记录", "我确认", "保存吧", "confirm", "yes, save")
    )
    return {
        "record_type": record_type,
        "value": value,
        "unit": unit,
        "measured_at": measured_at,
        "confirmed": confirmed,
    }


def missing_record_fields(candidate: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    record_type = candidate["record_type"]
    if record_type is None:
        missing.append("记录类型，例如体重、睡眠、血压或饮食")
        return missing
    if not candidate["value"]:
        values = {
            "weight": "体重数值和 kg 或 lb 单位",
            "sleep": "睡眠时长，例如 7 小时或 420 分钟",
            "blood_pressure": "收缩压/舒张压数值，例如 120/80",
            "diet": "饮食描述，格式为饮食记录：具体内容",
        }
        missing.append(values[record_type])
    if record_type == "blood_pressure" and candidate["unit"] is None:
        missing.append("血压单位 mmHg")
    if candidate["measured_at"] is None:
        missing.append("带时区的测量时间，例如 2026-12-11T08:00:00+08:00")
    return missing


def record_clarification(missing: list[str]) -> str:
    if len(missing) == 1 and missing[0] == "需要明确确认后才会保存":
        return "请明确回复“确认保存”，我才会写入这条健康记录。"
    return f"为了安全保存记录，还需要补充{'、'.join(missing)}。请按示例提供，确认后我才会写入。"


def summarize_record_candidate(candidate: dict[str, Any]) -> str:
    record_type = candidate["record_type"]
    value = candidate["value"]
    measured_at = candidate["measured_at"].isoformat()
    if record_type == "weight":
        description = f"体重 {value['value']} {candidate['unit']}"
    elif record_type == "sleep":
        description = f"睡眠时长 {value['duration_minutes']} 分钟"
    elif record_type == "blood_pressure":
        description = f"血压 {value['systolic']}/{value['diastolic']} {candidate['unit']}"
    else:
        description = f"饮食记录 {value['description']}"
    return f"{description}，测量时间 {measured_at}"


async def tool_subgraph(state: AgentState, runtime: Runtime[AgentToolContext]) -> dict[str, Any]:
    intent = state["intent"]
    context = runtime.context

    if intent == "RECORD_WRITE":
        collected_text = context.get("pending_record_text", state.get("pending_record_text", state["normalized_input"]))
        for _ in range(3):
            if any(term in collected_text.lower() for term in URGENT_TERMS):
                return {"safety_decision": "REFER", "risk_level": "L2",
                        "risk_tags": ["POTENTIAL_URGENT_SYMPTOM"], "run_status": "COMPLETED",
                        "tool_name": "", "tool_result": {}, "pending_record_text": ""}
            candidate = parse_record_candidate(collected_text)
            missing = missing_record_fields(candidate)
            if missing:
                reply = interrupt({"kind": "slot_filling", "question": record_clarification(missing),
                                   "collected_text": collected_text})
                if any(term in str(reply).lower() for term in ("取消", "不要保存", "不保存", "cancel", "don't save")):
                    return {"run_status": "CANCELLED", "tool_name": "record_health_record", "tool_result": {},
                            "pending_record_text": ""}
                collected_text = context.get("pending_record_text", f"{collected_text}\n{reply}")
                continue
            if not candidate["confirmed"]:
                summary = summarize_record_candidate(candidate)
                reply = interrupt({
                    "kind": "record_confirmation",
                    "question": f"请确认以下内容正确后回复“确认保存”，我才会写入。{summary}。",
                    "record": candidate,
                    "collected_text": collected_text,
                })
                if any(term in str(reply).lower() for term in ("取消", "不要保存", "不保存", "cancel", "don't save")):
                    return {"run_status": "CANCELLED", "tool_name": "record_health_record", "tool_result": {},
                            "pending_record_text": ""}
                collected_text = context.get("pending_record_text", f"{collected_text}\n{reply}")
                continue
            try:
                result = await TOOL_REGISTRY.execute(
                    "record_health_record",
                    {
                        "record_type": candidate["record_type"],
                        "value": candidate["value"],
                        "unit": candidate["unit"],
                        "measured_at": candidate["measured_at"],
                        "confirmed": True,
                    },
                    context,
                )
            except ValidationError:
                reply = interrupt({
                    "kind": "slot_validation",
                    "question": "记录内容格式不符合要求，请核对数值、单位和测量时间后重试。",
                    "collected_text": collected_text,
                })
                if any(term in str(reply).lower() for term in ("取消", "不要保存", "不保存", "cancel", "don't save")):
                    return {"run_status": "CANCELLED", "tool_name": "record_health_record", "tool_result": {}}
                collected_text = context.get("pending_record_text", f"{collected_text}\n{reply}")
                continue
            return {
                "tool_name": "record_health_record",
                "tool_result": result,
                "pending_record_text": "",
                "record_display_measured_at": candidate["measured_at"].isoformat(),
            }
        return {
            "run_status": "FAILED",
            "error_code": "SLOT_LIMIT_EXCEEDED",
            "tool_name": "record_health_record",
            "tool_result": {},
        }

    if intent == "PROFILE_QUERY":
        message = state["normalized_input"]
        is_record_query = any(term in message.lower() for term in ("记录", "record"))
        if is_record_query:
            result = await TOOL_REGISTRY.execute(
                "get_health_records",
                {"record_type": find_record_type(message), "limit": 100},
                context,
            )
            return {"tool_name": "get_health_records", "tool_result": result}
        result = await TOOL_REGISTRY.execute("get_health_profile", {}, context)
        return {"tool_name": "get_health_profile", "tool_result": result}

    metric = find_record_type(state["normalized_input"])
    if metric is None:
        metric = interrupt({
            "kind": "trend_metric",
            "question": "你想查看哪类记录的趋势，例如体重、睡眠或血压？",
        })
        metric = find_record_type(str(metric))
    if metric is None:
        return {"run_status": "FAILED", "error_code": "TREND_METRIC_REQUIRED", "tool_result": {}}
    start, end = parse_trend_range(state["normalized_input"])
    result = await TOOL_REGISTRY.execute(
        "get_health_trends", {"metric": metric, "start": start, "end": end}, context,
    )
    return {"tool_name": "get_health_trends", "tool_result": result}


def response_finalize(state: AgentState) -> dict[str, Any]:
    citations = []
    status = "COMPLETED"
    if state["safety_decision"] == "REFER":
        response = "如果你正在经历严重或突发症状，请立即联系当地急救服务或及时寻求专业医疗帮助。VitaAgent 不能处理紧急医疗情况。"
    elif state.get("run_status") == "CANCELLED":
        response = "已取消这次健康记录写入，没有保存数据。"
        status = "CANCELLED"
    elif state.get("error_code"):
        response = "目前缺少可靠完成这项操作所需的信息，暂时没有执行任何写入。请新建会话并重新描述任务。"
        status = "FAILED"
    elif state.get("tool_name") == "record_health_record":
        result = state["tool_result"]
        measured_at = state.get("record_display_measured_at", result["measured_at"])
        duration = result["value"].get("duration_minutes")
        if duration is not None and float(duration).is_integer():
            duration = int(duration)
        details = f"，时长 {duration} 分钟" if result["record_type"] == "sleep" else ""
        response = f"已保存{result['record_type']}记录{details}，测量时间为 {measured_at}。"
        status = "COMPLETED"
    elif state.get("tool_name") == "get_health_profile":
        profile = state["tool_result"]
        fields = profile["confirmed_fields"]
        response = f"已查询健康档案。当前有 {len(fields)} 项已确认资料。" if fields else "你的健康档案中还没有已确认的资料。"
        status = "COMPLETED"
    elif state.get("tool_name") == "get_health_records":
        records = state["tool_result"]
        response = f"已查询到 {len(records)} 条匹配的健康记录。" if records else "目前没有符合条件的健康记录。"
        status = "COMPLETED"
    elif state.get("tool_name") == "get_health_trends":
        trend = state["tool_result"]
        count = trend["sample_count"]
        range_data = trend["range"]
        if range_data["start"] is None:
            range_description = "在全部可用时间范围内"
        else:
            range_description = f"在 {range_data['start'][:10]} 至 {range_data['end'][:10]} 之间"
        summary = ""
        statistics = trend["statistics"]
        if trend["metric"] == "weight" and statistics["mean"] is not None:
            unit = f" {trend['unit']}" if trend["unit"] else ""
            summary = (
                f"，最小值 {statistics['min']:g}{unit}，平均值 {statistics['mean']:.1f}{unit}，"
                f"最大值 {statistics['max']:g}{unit}，首末变化 {statistics['delta']:+g}{unit}"
            )
        response = (
            f"{range_description}找到 {count} 条{trend['metric']}记录{summary}。"
            "统计仅描述记录变化，不作诊断。"
        )
        warnings = trend["data_quality"]["warnings"]
        if warnings:
            response += " 数据质量提示：" + "；".join(warnings) + "。"
        status = "COMPLETED"
    elif state.get("intent") == "KNOWLEDGE_QA" and state.get("response"):
        response = state["response"]
        allowed = {item["evidence_id"] for item in state.get("evidence", [])}
        citations = [item for item in state.get("citations", []) if item["evidence_id"] in allowed]
        status = "COMPLETED"
    else:
        responses: dict[Intent, str] = {
            "RECORD_WRITE": "我可以帮你整理健康记录。",
            "TREND_ANALYSIS": "无法确定要分析的记录类型。",
            "PROFILE_QUERY": "无法查询个人健康数据。",
            "UNSUPPORTED": "VitaAgent 提供一般健康信息和记录管理，不提供诊断、处方或调整处方治疗的建议。",
            "CHITCHAT": "你好，我可以帮助你整理健康记录或解释一般健康知识。",
            "KNOWLEDGE_QA": "当前知识检索和模型生成服务尚未配置完成，因此我无法为这个问题提供经过来源核验的回答。",
            "CLARIFICATION": "请补充当前任务所需的信息。",
        }
        response = responses[state["intent"]]
        status = "COMPLETED"
    return {"response": response, "run_status": status, "citations": citations}


def create_agent_graph(checkpointer=None):
    graph = StateGraph(AgentState, context_schema=AgentToolContext)
    graph.add_node("normalize_input", normalize_input)
    graph.add_node("safety_check", safety_check)
    graph.add_node("intent_router", intent_router)
    graph.add_node("tool_subgraph", tool_subgraph)
    graph.add_node("rag_subgraph", rag_subgraph)
    graph.add_node("response_finalize", response_finalize)
    graph.add_edge(START, "normalize_input")
    graph.add_edge("normalize_input", "safety_check")
    graph.add_conditional_edges(
        "safety_check",
        route_after_safety,
        {"intent_router": "intent_router", "response_finalize": "response_finalize"},
    )
    graph.add_conditional_edges(
        "intent_router",
        route_after_intent,
        {"tool_subgraph": "tool_subgraph", "rag_subgraph": "rag_subgraph", "response_finalize": "response_finalize"},
    )
    graph.add_edge("tool_subgraph", "response_finalize")
    graph.add_edge("rag_subgraph", "response_finalize")
    graph.add_edge("response_finalize", END)
    return graph.compile(checkpointer=checkpointer)
