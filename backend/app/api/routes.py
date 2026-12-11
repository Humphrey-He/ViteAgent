import asyncio
import hashlib
import json
import random
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from langgraph.types import Command
from openai import APIConnectionError, APIStatusError, APITimeoutError
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.events import create_run_event_callback
from app.agent.graph import create_agent_graph
from app.agent.state import (
    CURRENT_STATE_SCHEMA_VERSION,
    SUPPORTED_STATE_SCHEMA_VERSIONS,
)
from app.core.auth import get_current_user
from app.core.config import get_settings
from app.core.database import get_session, get_session_factory
from app.models import AgentRun, Conversation, Message, RunEvent, User
from app.schemas import RecordCreate
from app.services.health import (
    calculate_health_trend,
    create_health_record,
    get_health_profile,
    list_health_records,
)

router = APIRouter()
RUN_LEASE_SECONDS = 90
RUN_HEARTBEAT_SECONDS = 20
MAX_RUN_ATTEMPTS = 3
MAX_RETRY_BACKOFF_SECONDS = 60


class ConversationCreate(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class AgentRunRequest(BaseModel):
    conversation_id: UUID
    message: str = Field(min_length=1, max_length=10000)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=200)
    stream: bool = True


class ResumeRequest(BaseModel):
    message: str = Field(min_length=1, max_length=10000)


def serialize_conversation(conversation: Conversation, messages: list[Message] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": str(conversation.id),
        "title": conversation.title,
        "status": conversation.status.lower(),
        "created_at": conversation.created_at.isoformat(),
        "updated_at": conversation.updated_at.isoformat(),
    }
    if messages is not None:
        result["messages"] = [
            {"id": str(message.id), "role": message.role.lower(), "content": message.content,
             "created_at": message.created_at.isoformat()}
            for message in messages
        ]
    return result


def build_run_metadata(state: dict[str, Any], run_status: str) -> dict[str, Any]:
    settings = get_settings()
    metadata = {key: state.get(key) for key in (
        "evidence", "evidence_status", "retrieval_mode", "generation_mode", "warnings", "claims",
        "prompt_version", "token_usage", "model_latency_ms", "model_error_code",
        "rewritten_query", "risk_tags", "safety_decision",
    )}
    metadata.update({
        "state_schema_version": state.get("state_schema_version", CURRENT_STATE_SCHEMA_VERSION),
        "model_provider": settings.model_provider,
        "model_name": settings.model_name,
        "embedding_model_name": settings.embedding_model_name,
        "reranker_model_name": settings.reranker_model_name,
        "index_version": "knowledge-index-v1",
        "pending_record_text": state.get("pending_record_text") if run_status == "WAITING_FOR_USER" else None,
    })
    return metadata


def validate_state_schema_version(metadata: dict[str, Any]) -> None:
    version = metadata.get("state_schema_version", 0)
    if isinstance(version, bool) or not isinstance(version, int) or version not in SUPPORTED_STATE_SCHEMA_VERSIONS:
        raise HTTPException(status_code=409, detail="run state schema version is not supported")


def serialize_run(run: AgentRun) -> dict[str, Any]:
    return {
        "run_id": str(run.id),
        "conversation_id": str(run.conversation_id),
        "thread_id": str(run.thread_id),
        "trace_id": str(run.trace_id),
        "run_status": run.status,
        "intent": run.intent,
        "risk_level": run.risk_level,
        "response": run.response,
        "citations": run.citations,
        "error_code": run.error_code,
        "error_message": run.error_message,
    }


def prepare_run_output(state: dict[str, Any]) -> dict[str, Any]:
    output = dict(state)
    interrupts = output.pop("__interrupt__", ())
    if interrupts:
        interrupt_value = interrupts[0].value
        output["run_status"] = "WAITING_FOR_USER"
        output["response"] = interrupt_value["question"]
        output["awaiting_user_confirmation"] = True
        if "collected_text" in interrupt_value:
            output["pending_record_text"] = interrupt_value["collected_text"]
    else:
        output.setdefault("awaiting_user_confirmation", False)
    return output


def is_retryable_run_error(error: Exception) -> bool:
    if isinstance(error, (TimeoutError, ConnectionError, APIConnectionError, OperationalError)):
        return True
    return isinstance(error, APIStatusError) and (error.status_code == 429 or error.status_code >= 500)


def run_error_code(error: Exception) -> str:
    if isinstance(error, (TimeoutError, APITimeoutError)):
        return "MODEL_TIMEOUT"
    if isinstance(error, APIStatusError):
        if error.status_code == 429:
            return "MODEL_RATE_LIMITED"
        if error.status_code >= 500:
            return "MODEL_UPSTREAM_ERROR"
        return "MODEL_REQUEST_REJECTED"
    if isinstance(error, APIConnectionError):
        return "MODEL_CONNECTION_ERROR"
    return "AGENT_EXECUTION_FAILED"


def run_error_response(error_code: str) -> str:
    if error_code == "MODEL_RATE_LIMITED":
        return "模型服务当前请求繁忙，尚未完成回答。请稍后重试。"
    if error_code in {"MODEL_TIMEOUT", "MODEL_CONNECTION_ERROR", "MODEL_UPSTREAM_ERROR"}:
        return "模型服务暂时无法完成回答，请稍后重试。"
    return "本次运行未能完成。请检查问题后重试。"


def retry_backoff_seconds(attempt_count: int) -> float:
    cap = min(MAX_RETRY_BACKOFF_SECONDS, 2 ** max(0, attempt_count - 1))
    return cap + random.uniform(0, cap * 0.25)


def public_run_output(state: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "run_id",
        "conversation_id",
        "thread_id",
        "trace_id",
        "run_status",
        "intent",
        "risk_level",
        "safety_decision",
        "response",
        "citations",
        "awaiting_user_confirmation",
        "error_code",
        "evidence_status", "retrieval_mode", "generation_mode", "warnings", "claims",
        "prompt_version", "token_usage", "model_latency_ms", "model_error_code",
    )
    return {key: state[key] for key in keys if key in state}


async def persist_run_events(session: AsyncSession, run_id: UUID, state: dict[str, Any]) -> None:
    sequence = int(await session.scalar(select(func.coalesce(func.max(RunEvent.sequence), 0)).where(RunEvent.run_id == run_id)))
    existing_names = set((await session.scalars(
        select(RunEvent.name).where(RunEvent.run_id == run_id)
    )).all())
    first_event = "run.queued" if state["run_status"] == "QUEUED" else "run.started" if sequence == 0 else "run.updated"
    events: list[tuple[str, dict[str, Any]]] = [(first_event, {})]
    events.append(("status.changed", {"status": state["run_status"]}))
    if state.get("evidence") and "evidence.ready" not in existing_names:
        events.append(("evidence.ready", {"evidence": state["evidence"]}))
    if state.get("tool_name") and "tool.completed" not in existing_names:
        events.append(("tool.completed", {"tool_name": state["tool_name"]}))
    if state.get("response"):
        events.append(("message.completed", {"response": state["response"]}))
    if state["run_status"] == "WAITING_FOR_USER":
        events.append(("clarification.required", {"question": state["response"]}))
    if state["run_status"] != "QUEUED":
        events.append((f"run.{state['run_status'].lower()}", {"status": state["run_status"]}))
    for offset, (name, data) in enumerate(events, start=1):
        session.add(RunEvent(run_id=run_id, sequence=sequence + offset, name=name, data=data))


async def persist_emitted_events(
    session: AsyncSession, run_id: UUID, emitted_events: list[tuple[str, dict[str, Any]]],
) -> None:
    sequence = int(await session.scalar(select(func.coalesce(func.max(RunEvent.sequence), 0)).where(
        RunEvent.run_id == run_id
    )))
    for offset, (name, data) in enumerate(emitted_events, start=1):
        session.add(RunEvent(run_id=run_id, sequence=sequence + offset, name=name, data=data))


async def claim_next_run(session_factory: Any) -> dict[str, UUID] | None:
    now = datetime.now(UTC)
    async with session_factory() as session:
        run = await session.scalar(
            select(AgentRun)
            .where(or_(
                and_(
                    AgentRun.status.in_({"QUEUED", "NEW"}),
                    or_(AgentRun.available_at.is_(None), AgentRun.available_at <= now),
                ),
                and_(
                    AgentRun.status == "PROCESSING",
                    or_(AgentRun.lease_expires_at.is_(None), AgentRun.lease_expires_at < now),
                    AgentRun.attempt_count < MAX_RUN_ATTEMPTS,
                ),
            ))
            .order_by(AgentRun.created_at, AgentRun.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if run is None:
            return None
        was_recovery = run.status == "PROCESSING"
        run.status = "PROCESSING"
        run.available_at = None
        run.lease_expires_at = now + timedelta(seconds=RUN_LEASE_SECONDS)
        run.attempt_count += 1
        sequence = int(await session.scalar(select(func.coalesce(func.max(RunEvent.sequence), 0)).where(
            RunEvent.run_id == run.id
        )))
        session.add(RunEvent(
            run_id=run.id, sequence=sequence + 1,
            name="run.recovered" if was_recovery else "run.started",
            data={"attempt": run.attempt_count, "recovered": was_recovery},
        ))
        session.add(RunEvent(
            run_id=run.id, sequence=sequence + 2, name="status.changed", data={"status": "PROCESSING"},
        ))
        message_id = run.input_message_id
        if message_id is None:
            run.status = "FAILED"
            run.error_code = "RUN_INPUT_MISSING"
            run.error_message = "The queued user message is missing."
            run.finished_at = now
            run.lease_expires_at = None
            session.add(RunEvent(
                run_id=run.id, sequence=sequence + 3, name="run.failed", data={"error_code": run.error_code},
            ))
            await session.commit()
            return None
        await session.commit()
        return {"run_id": run.id, "conversation_id": run.conversation_id, "user_id": run.user_id,
                "thread_id": run.thread_id, "trace_id": run.trace_id, "message_id": message_id}


async def renew_run_lease(run_id: UUID, session_factory: Any, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=RUN_HEARTBEAT_SECONDS)
        except TimeoutError:
            async with session_factory() as session:
                run = await session.scalar(select(AgentRun).where(AgentRun.id == run_id).with_for_update())
                if run is None or run.status != "PROCESSING":
                    return
                run.lease_expires_at = datetime.now(UTC) + timedelta(seconds=RUN_LEASE_SECONDS)
                await session.commit()


async def execute_run_in_background(*, job: dict[str, UUID], graph: Any, session_factory: Any) -> None:
    run_id = job["run_id"]
    user_id = job["user_id"]
    lease_stop = asyncio.Event()
    lease_task = asyncio.create_task(renew_run_lease(run_id, session_factory, lease_stop))
    try:
        async with session_factory() as session:
            run = await session.scalar(select(AgentRun).where(AgentRun.id == run_id, AgentRun.user_id == user_id))
            conversation = await session.scalar(select(Conversation).where(
                Conversation.id == job["conversation_id"], Conversation.user_id == user_id,
            ))
            message = await session.get(Message, job["message_id"])
            if run is None or conversation is None or message is None or run.status != "PROCESSING":
                return
            try:
                state = await graph.ainvoke(
                    {
                        "user_id": str(user_id), "conversation_id": str(job["conversation_id"]),
                        "thread_id": str(job["thread_id"]), "run_id": str(run_id), "trace_id": str(job["trace_id"]),
                        "user_input": message.content, "run_status": "PROCESSING", "citations": [],
                        "input_message_id": str(message.id),
                    },
                    config={"configurable": {"thread_id": str(job["thread_id"])}},
                    context={
                        "session": session, "user_id": user_id, "run_id": run_id, "thread_id": job["thread_id"],
                        "trace_id": job["trace_id"], "permission_scopes": {"health:read", "health:write"},
                        "emit_event": create_run_event_callback(session_factory, run_id),
                    },
                )
                state = prepare_run_output(state)
                await session.refresh(run)
                if run.status == "CANCELLED":
                    await session.rollback()
                    return
                run.status = state["run_status"]
                run.intent = state.get("intent")
                run.risk_level = state["risk_level"]
                run.response = state["response"]
                run.citations = state["citations"]
                run.metadata_json = build_run_metadata(state, run.status)
                run.finished_at = None if run.status in {"WAITING_FOR_USER", "TOOL_PENDING"} else datetime.now(UTC)
                run.lease_expires_at = None
                timestamp = run.finished_at or datetime.now(UTC)
                session.add(Message(
                    conversation_id=job["conversation_id"], user_id=user_id, role="ASSISTANT",
                    content=state["response"], created_at=timestamp,
                ))
                conversation.updated_at = timestamp
                await persist_run_events(session, run_id, state)
                await session.commit()
            except Exception as error:
                await session.rollback()
                run = await session.scalar(select(AgentRun).where(AgentRun.id == run_id, AgentRun.user_id == user_id))
                if run is None or run.status == "CANCELLED":
                    return
                if run.attempt_count < MAX_RUN_ATTEMPTS and is_retryable_run_error(error):
                    delay = retry_backoff_seconds(run.attempt_count)
                    run.status = "QUEUED"
                    run.lease_expires_at = None
                    run.available_at = datetime.now(UTC) + timedelta(seconds=delay)
                    sequence = int(await session.scalar(select(func.coalesce(func.max(RunEvent.sequence), 0)).where(
                        RunEvent.run_id == run_id
                    )))
                    session.add(RunEvent(run_id=run_id, sequence=sequence + 1, name="run.retrying",
                                         data={"attempt": run.attempt_count, "retry_delay_seconds": delay,
                                               "error_code": run_error_code(error)}))
                    session.add(RunEvent(run_id=run_id, sequence=sequence + 2, name="status.changed",
                                         data={"status": "QUEUED"}))
                    await session.commit()
                    return
                run.status = "FAILED"
                run.error_code = run_error_code(error)
                run.response = run_error_response(run.error_code)
                run.error_message = "The Agent run failed before it could produce a response."
                run.finished_at = datetime.now(UTC)
                run.lease_expires_at = None
                run.available_at = None
                await persist_run_events(session, run_id, {
                    "run_status": "FAILED", "response": "", "error_code": run.error_code,
                })
                await session.commit()
    finally:
        lease_stop.set()
        await lease_task


async def fail_exhausted_runs(session_factory: Any) -> None:
    now = datetime.now(UTC)
    async with session_factory() as session:
        exhausted_runs = list((await session.scalars(
            select(AgentRun).where(
                AgentRun.status == "PROCESSING",
                or_(AgentRun.lease_expires_at.is_(None), AgentRun.lease_expires_at < now),
                AgentRun.attempt_count >= MAX_RUN_ATTEMPTS,
            ).with_for_update(skip_locked=True)
        )).all())
        for run in exhausted_runs:
            run.status = "FAILED"
            run.error_code = "AGENT_EXECUTION_FAILED"
            run.error_message = "The Agent run exceeded the maximum number of attempts."
            run.finished_at = now
            run.lease_expires_at = None
            sequence = int(await session.scalar(select(func.coalesce(func.max(RunEvent.sequence), 0)).where(
                RunEvent.run_id == run.id
            )))
            session.add_all([
                RunEvent(run_id=run.id, sequence=sequence + 1, name="run.failed",
                         data={"status": "FAILED", "error_code": run.error_code}),
                RunEvent(run_id=run.id, sequence=sequence + 2, name="status.changed", data={"status": "FAILED"}),
            ])
        if exhausted_runs:
            await session.commit()


async def run_durable_worker(application: Any, stop: asyncio.Event) -> None:
    session_factory = application.state.agent_session_factory
    while not stop.is_set():
        await fail_exhausted_runs(session_factory)
        job = await claim_next_run(session_factory)
        if job is None:
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.5)
            except TimeoutError:
                continue
            return
        await execute_run_in_background(
            job=job, graph=application.state.agent_graph, session_factory=session_factory,
        )


@router.get("/health")
async def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "vitaagent-api"}


@router.post("/conversations", status_code=201)
async def create_conversation(
    payload: ConversationCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    conversation = Conversation(user_id=user.id, title=payload.title)
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)
    return serialize_conversation(conversation)


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    conversation = await session.scalar(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user.id)
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    messages = list((await session.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id, Message.user_id == user.id)
        .order_by(Message.created_at, Message.id)
    )).all())
    return serialize_conversation(conversation, messages)


@router.post("/agent/runs", status_code=201)
async def create_run(
    payload: AgentRunRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    conversation = await session.scalar(
        select(Conversation).where(
            Conversation.id == payload.conversation_id,
            Conversation.user_id == user.id,
            Conversation.status == "ACTIVE",
        )
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="active conversation not found")

    existing_request = None
    if payload.client_request_id is not None:
        existing_request = await session.scalar(select(AgentRun).where(
            AgentRun.conversation_id == conversation.id,
            AgentRun.client_request_id == payload.client_request_id,
        ))
    if existing_request is not None:
        if existing_request.request_hash != hashlib.sha256(payload.message.encode("utf-8")).hexdigest():
            raise HTTPException(status_code=409, detail="client_request_id was already used for another message")
        if payload.stream:
            response.status_code = 202
        return {**serialize_run(existing_request), "awaiting_user_confirmation": existing_request.status == "WAITING_FOR_USER"}

    active_run = await session.scalar(select(AgentRun.id).where(
        AgentRun.conversation_id == conversation.id,
        AgentRun.status.in_({"QUEUED", "NEW", "PROCESSING", "WAITING_FOR_USER", "TOOL_PENDING"}),
    ))
    if active_run is not None:
        raise HTTPException(status_code=409, detail="conversation already has an active run")

    conversation_id = conversation.id
    now = datetime.now(UTC)
    run_id = uuid4()
    trace_id = uuid4()
    request_hash = hashlib.sha256(payload.message.encode("utf-8")).hexdigest()
    run = AgentRun(
        id=run_id,
        conversation_id=conversation.id,
        user_id=user.id,
        thread_id=conversation.thread_id,
        trace_id=trace_id,
        client_request_id=payload.client_request_id,
        request_hash=request_hash,
        status="QUEUED" if payload.stream else "PROCESSING",
        started_at=now,
    )
    if payload.stream:
        queued_message = Message(
            conversation_id=conversation.id, user_id=user.id, role="USER", content=payload.message,
            created_at=now,
        )
        session.add(queued_message)
        await session.flush()
        run.input_message_id = queued_message.id
    session.add(run)
    if payload.stream:
        conversation.updated_at = now
        await persist_run_events(session, run_id, {"run_status": "QUEUED", "response": ""})
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing = None
        if payload.client_request_id is not None:
            existing = await session.scalar(
                select(AgentRun).where(
                    AgentRun.conversation_id == conversation_id,
                    AgentRun.client_request_id == payload.client_request_id,
                )
            )
        if existing is None:
            active = await session.scalar(select(AgentRun).where(
                AgentRun.conversation_id == conversation_id,
                AgentRun.status.in_({"QUEUED", "NEW", "PROCESSING", "WAITING_FOR_USER", "TOOL_PENDING"}),
            ))
            if active is not None:
                raise HTTPException(status_code=409, detail="conversation already has an active run") from None
            raise
        if existing.request_hash != request_hash:
            raise HTTPException(
                status_code=409,
                detail="client_request_id was already used for another message",
            ) from None
        if payload.stream:
            response.status_code = 202
        return {
            **serialize_run(existing),
            "awaiting_user_confirmation": existing.status == "WAITING_FOR_USER",
        }

    if payload.stream:
        response.status_code = 202
        return {"run_id": str(run_id), "conversation_id": str(conversation.id),
                "thread_id": str(conversation.thread_id), "trace_id": str(trace_id),
                "run_status": "QUEUED", "response": None, "citations": [],
                "awaiting_user_confirmation": False}

    graph = getattr(request.app.state, "agent_graph", None) or create_agent_graph()
    emitted_events: list[tuple[str, dict[str, Any]]] = []

    async def collect_event(name: str, data: dict[str, Any]) -> None:
        emitted_events.append((name, data))

    try:
        state = await graph.ainvoke(
            {
                "user_id": str(user.id),
                "conversation_id": str(conversation.id),
                "thread_id": str(conversation.thread_id),
                "run_id": str(run_id),
                "trace_id": str(trace_id),
                "user_input": payload.message,
                "input_message_id": None,
                "run_status": "PROCESSING",
                "citations": [],
            },
            config={"configurable": {"thread_id": str(conversation.thread_id)}},
            context={
                "session": session,
                "user_id": user.id,
                "run_id": run_id,
                "thread_id": conversation.thread_id,
                "trace_id": trace_id,
                "permission_scopes": {"health:read", "health:write"},
                "emit_event": collect_event,
            },
        )
    except Exception as error:
        await session.rollback()
        failed_run = await session.get(AgentRun, run_id)
        if failed_run is not None:
            failed_run.status = "FAILED"
            failed_run.error_code = run_error_code(error)
            failed_run.response = run_error_response(failed_run.error_code)
            failed_run.error_message = "The Agent run failed before it could produce a response."
            failed_run.finished_at = datetime.now(UTC)
            await persist_emitted_events(session, run_id, emitted_events)
            sequence = int(await session.scalar(select(func.coalesce(
                func.max(RunEvent.sequence), 0,
            )).where(RunEvent.run_id == run_id)))
            session.add_all([
                RunEvent(run_id=run_id, sequence=sequence + 1, name="run.failed", data={
                    "status": "FAILED", "error_code": failed_run.error_code,
                }),
                RunEvent(run_id=run_id, sequence=sequence + 2, name="status.changed", data={"status": "FAILED"}),
            ])
            await session.commit()
            return serialize_run(failed_run)
        raise
    state = prepare_run_output(state)
    run.status = state["run_status"]
    run.intent = state.get("intent")
    run.risk_level = state["risk_level"]
    run.response = state["response"]
    run.citations = state["citations"]
    run.metadata_json = build_run_metadata(state, run.status)
    run.finished_at = None if state["run_status"] == "WAITING_FOR_USER" else datetime.now(UTC)
    session.add_all([
        run,
        Message(
            conversation_id=conversation.id,
            user_id=user.id,
            role="USER",
            content=payload.message,
            created_at=now,
        ),
        Message(
            conversation_id=conversation.id,
            user_id=user.id,
            role="ASSISTANT",
            content=state["response"],
            created_at=now + timedelta(microseconds=1),
        ),
    ])
    conversation.updated_at = now
    await persist_emitted_events(session, run_id, emitted_events)
    await persist_run_events(session, run_id, state)
    await session.commit()
    return public_run_output(state)


@router.get("/agent/runs/{run_id}")
async def get_run(
    run_id: UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    run = await session.scalar(select(AgentRun).where(AgentRun.id == run_id, AgentRun.user_id == user.id))
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    events = list((await session.scalars(
        select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.sequence)
    )).all())
    return {**serialize_run(run), **run.metadata_json, "events": [
        {"sequence": event.sequence, "name": event.name, "data": event.data,
         "created_at": event.created_at.isoformat()} for event in events
    ]}


@router.post("/agent/runs/{run_id}/resume")
async def resume_run(
    run_id: UUID,
    payload: ResumeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    run = await session.scalar(
        select(AgentRun).where(AgentRun.id == run_id, AgentRun.user_id == user.id).with_for_update()
    )
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status != "WAITING_FOR_USER":
        raise HTTPException(status_code=409, detail="run is not waiting for user input")
    validate_state_schema_version(run.metadata_json)
    conversation = await session.get(Conversation, run.conversation_id)
    if conversation is None or conversation.user_id != user.id:
        raise HTTPException(status_code=404, detail="conversation not found")

    graph = getattr(request.app.state, "agent_graph", None) or create_agent_graph()
    pending_record_text = run.metadata_json.get("pending_record_text")
    context: dict[str, Any] = {
        "session": session,
        "user_id": user.id,
        "run_id": run.id,
        "thread_id": conversation.thread_id,
        "trace_id": run.trace_id,
        "permission_scopes": {"health:read", "health:write"},
    }
    emitted_events: list[tuple[str, dict[str, Any]]] = []

    async def collect_event(name: str, data: dict[str, Any]) -> None:
        emitted_events.append((name, data))

    context["emit_event"] = collect_event
    if pending_record_text is not None:
        combined_text = f"{pending_record_text}\n{payload.message}"
        if len(combined_text) > 10000:
            raise HTTPException(status_code=413, detail="collected record details exceed the supported length")
        context["pending_record_text"] = combined_text
    state = await graph.ainvoke(
        Command(resume=payload.message),
        config={"configurable": {"thread_id": str(conversation.thread_id)}},
        context=context,
    )
    state = prepare_run_output(state)
    run.status = state.get("run_status", "COMPLETED")
    run.intent = state.get("intent", run.intent)
    run.risk_level = state.get("risk_level", run.risk_level)
    run.response = state.get("response", run.response)
    run.citations = state.get("citations", run.citations)
    run.metadata_json = build_run_metadata(state, run.status)
    completed_at = datetime.now(UTC) if run.status not in {"WAITING_FOR_USER", "TOOL_PENDING"} else None
    run.finished_at = completed_at
    session.add_all([
        Message(
            conversation_id=conversation.id,
            user_id=user.id,
            role="USER",
            content=payload.message,
            created_at=completed_at or datetime.now(UTC),
        ),
        Message(
            conversation_id=conversation.id,
            user_id=user.id,
            role="ASSISTANT",
            content=state["response"],
            created_at=(completed_at or datetime.now(UTC)) + timedelta(microseconds=1),
        ),
    ])
    conversation.updated_at = run.finished_at or datetime.now(UTC)
    await persist_emitted_events(session, run.id, emitted_events)
    await persist_run_events(session, run_id, state)
    await session.commit()
    return {**serialize_run(run), **run.metadata_json,
            "awaiting_user_confirmation": state.get("awaiting_user_confirmation", False)}


@router.post("/agent/runs/{run_id}/cancel")
async def cancel_run(
    run_id: UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    run = await session.scalar(
        select(AgentRun).where(AgentRun.id == run_id, AgentRun.user_id == user.id).with_for_update()
    )
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status not in {"QUEUED", "NEW", "PROCESSING", "WAITING_FOR_USER", "TOOL_PENDING"}:
        raise HTTPException(status_code=409, detail="run is already in a terminal state")
    run.status = "CANCELLED"
    run.finished_at = datetime.now(UTC)
    run.lease_expires_at = None
    run.available_at = None
    await persist_run_events(session, run_id, {"run_status": "CANCELLED", "response": "", "citations": []})
    await session.commit()
    return serialize_run(run)


@router.get("/agent/runs/{run_id}/events")
async def run_events(
    run_id: UUID,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    run = await session.scalar(select(AgentRun).where(AgentRun.id == run_id, AgentRun.user_id == user.id))
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    session_factory = getattr(request.app.state, "agent_session_factory", get_session_factory())
    last_event_id = request.headers.get("last-event-id", "0")
    try:
        after_sequence = max(0, int(last_event_id))
    except ValueError:
        raise HTTPException(status_code=400, detail="Last-Event-ID must be a nonnegative integer") from None
    async def event_stream() -> AsyncIterator[str]:
        sequence = after_sequence
        heartbeat_at = asyncio.get_running_loop().time()
        while True:
            async with session_factory() as event_session:
                new_events = list((await event_session.scalars(
                    select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.sequence > sequence)
                    .order_by(RunEvent.sequence).limit(100)
                )).all())
                current_status = await event_session.scalar(
                    select(AgentRun.status).where(AgentRun.id == run_id, AgentRun.user_id == user.id)
                )
            if current_status is None:
                return
            for event in new_events:
                sequence = event.sequence
                payload = json.dumps({
                    **event.data, "run_id": str(run_id), "sequence": sequence,
                    "timestamp": event.created_at.isoformat(),
                }, ensure_ascii=False)
                yield f"id: {sequence}\nevent: {event.name}\ndata: {payload}\n\n"
            if current_status in {"COMPLETED", "FAILED", "CANCELLED", "WAITING_FOR_USER", "TOOL_PENDING"} and not new_events:
                payload = json.dumps({"run_id": str(run_id), "status": current_status}, ensure_ascii=False)
                yield f"event: run.snapshot\ndata: {payload}\n\n"
                return
            now = asyncio.get_running_loop().time()
            if now - heartbeat_at >= 15:
                yield ": keep-alive\n\n"
                heartbeat_at = now
            await asyncio.sleep(0.5)

    return StreamingResponse(
        event_stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/health/profile")
async def get_profile(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await get_health_profile(session, user.id)


@router.get("/health/records")
async def get_records(
    record_type: Literal["weight", "sleep", "blood_pressure", "diet"] | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    return await list_health_records(session, user.id, record_type, limit)


@router.post("/health/records", status_code=201)
async def add_record(
    payload: RecordCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await create_health_record(
        session,
        user.id,
        record_type=payload.record_type,
        value=payload.value,
        unit=payload.unit,
        measured_at=payload.measured_at,
        idempotency_key=payload.idempotency_key,
    )


@router.get("/health/trends")
async def get_trends(
    metric: Literal["weight", "sleep", "blood_pressure", "diet"],
    start: datetime | None = None,
    end: datetime | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    for name, value in (("start", start), ("end", end)):
        if value and (value.tzinfo is None or value.utcoffset() is None):
            raise HTTPException(status_code=422, detail=f"{name} must include a timezone")
    if start and end and end < start:
        raise HTTPException(status_code=422, detail="end must be later than or equal to start")
    return await calculate_health_trend(session, user.id, metric, start, end)
