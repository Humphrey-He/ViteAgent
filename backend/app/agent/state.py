from typing import Any, Literal, TypedDict

Intent = Literal[
    "KNOWLEDGE_QA",
    "PROFILE_QUERY",
    "RECORD_WRITE",
    "TREND_ANALYSIS",
    "CLARIFICATION",
    "CHITCHAT",
    "UNSUPPORTED",
]
RiskLevel = Literal["L0", "L1", "L2", "L3", "L4"]
CURRENT_STATE_SCHEMA_VERSION = 1
SUPPORTED_STATE_SCHEMA_VERSIONS = {0, CURRENT_STATE_SCHEMA_VERSION}


class AgentState(TypedDict, total=False):
    state_schema_version: int
    user_id: str
    conversation_id: str
    thread_id: str
    run_id: str
    trace_id: str
    user_input: str
    input_message_id: str | None
    normalized_input: str
    intent: Intent
    intent_confidence: float
    risk_level: RiskLevel
    risk_tags: list[str]
    safety_decision: str
    response: str
    citations: list[dict[str, Any]]
    run_status: str
    awaiting_user_confirmation: bool
    tool_name: str
    tool_result: Any
    error_code: str
    evidence: list[dict[str, Any]]
    evidence_status: str
    warnings: list[str]
    retrieval_mode: str
    generation_mode: str
    claims: list[dict[str, Any]]
    prompt_version: str
    token_usage: dict[str, Any]
    model_latency_ms: int
    model_error_code: str
    rewritten_query: str
    pending_record_text: str
    record_display_measured_at: str
