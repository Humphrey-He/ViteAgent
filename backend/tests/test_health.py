import asyncio
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient, Request, Response
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.api.routes as api_routes
from app.agent.graph import (
    classify_intent,
    create_agent_graph,
    load_recent_conversation_context,
    parse_record_candidate,
    parse_trend_range,
)
from app.api.routes import (
    claim_next_run,
    execute_run_in_background,
    is_retryable_run_error,
    run_durable_worker,
    run_error_code,
)
from app.core.auth import get_current_user
from app.core.database import get_session
from app.main import app
from app.models import (
    AgentRun,
    Base,
    HealthRecord,
    KnowledgeChunk,
    KnowledgeDocument,
    Message,
    RunEvent,
    ToolInvocation,
    User,
)

TEST_USER_ID = UUID("11111111-1111-4111-8111-111111111111")


@pytest_asyncio.fixture
async def test_session_factory(tmp_path: Path) -> AsyncIterator:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'vitaagent-test.sqlite'}",
        execution_options={"schema_translate_map": {"vitaagent": None}},
    )
    event.listen(engine.sync_engine, "connect", lambda connection, record: connection.execute("PRAGMA foreign_keys=ON"))

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield session_factory
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def client(test_session_factory) -> AsyncIterator[AsyncClient]:
    session_factory = test_session_factory
    async with session_factory() as session:
        session.add(User(id=TEST_USER_ID, auth_subject="test-user"))
        await session.commit()

    async def override_session() -> AsyncIterator:
        async with session_factory() as session:
            yield session

    async def override_user() -> User:
        return User(id=TEST_USER_ID, auth_subject="test-user")

    previous_graph = app.state.agent_graph
    previous_session_factory = app.state.agent_session_factory
    app.state.agent_graph = create_agent_graph(InMemorySaver())
    app.state.agent_session_factory = session_factory
    worker_stop = asyncio.Event()
    worker_task = asyncio.create_task(run_durable_worker(app, worker_stop))
    app.state.agent_worker_stop = worker_stop
    app.state.agent_worker_task = worker_task
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_current_user] = override_user
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as test_client:
            yield test_client
    finally:
        worker_stop.set()
        worker_task.cancel()
        await asyncio.gather(worker_task, return_exceptions=True)
        app.dependency_overrides.clear()
        app.state.agent_graph = previous_graph
        app.state.agent_session_factory = previous_session_factory


@pytest.mark.asyncio
async def test_health_check(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_conversation_and_run_are_persisted(client: AsyncClient) -> None:
    created = await client.post("/api/v1/conversations", json={"title": "健康知识"})
    assert created.status_code == 201
    conversation_id = created.json()["id"]

    run = await client.post(
        "/api/v1/agent/runs",
        json={"conversation_id": conversation_id, "message": "什么是收缩压？", "stream": False},
    )
    assert run.status_code == 201
    run_id = run.json()["run_id"]
    run_payload = run.json()
    assert run_payload["intent"] == "KNOWLEDGE_QA"
    assert len({conversation_id, run_payload["thread_id"], run_id, run_payload["trace_id"]}) == 4

    restored = await client.get(f"/api/v1/conversations/{conversation_id}")
    assert [message["role"] for message in restored.json()["messages"]] == ["user", "assistant"]
    assert (await client.get(f"/api/v1/agent/runs/{run_id}")).json()["run_status"] == "COMPLETED"


@pytest.mark.asyncio
async def test_agent_run_client_request_id_is_idempotent(client: AsyncClient) -> None:
    created = await client.post("/api/v1/conversations", json={"title": "idempotent run"})
    conversation_id = created.json()["id"]
    payload = {
        "conversation_id": conversation_id,
        "message": "hello",
        "client_request_id": "idempotent-client-request",
        "stream": False,
    }
    first = await client.post("/api/v1/agent/runs", json=payload)
    repeated = await client.post("/api/v1/agent/runs", json=payload)
    assert first.status_code == repeated.status_code == 201
    assert first.json()["run_id"] == repeated.json()["run_id"]
    assert len((await client.get(f"/api/v1/conversations/{conversation_id}")).json()["messages"]) == 2

    conflicting = await client.post(
        "/api/v1/agent/runs",
        json={**payload, "message": "different request"},
    )
    assert conflicting.status_code == 409


@pytest.mark.asyncio
async def test_agent_rejects_parallel_active_runs_for_conversation(client: AsyncClient) -> None:
    created = await client.post("/api/v1/conversations", json={"title": "single active run"})
    conversation_id = created.json()["id"]
    first = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation_id, "message": "帮我记录一下体重", "stream": False,
    })
    second = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation_id, "message": "帮我记录一下睡眠", "stream": False,
    })
    assert first.json()["run_status"] == "WAITING_FOR_USER"
    assert second.status_code == 409


@pytest.mark.asyncio
async def test_user_data_endpoints_enforce_ownership(
    client: AsyncClient, test_session_factory,
) -> None:
    conversation = await client.post("/api/v1/conversations", json={"title": "owned by first user"})
    conversation_id = conversation.json()["id"]
    run = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation_id, "message": "hello", "stream": False,
    })
    run_id = run.json()["run_id"]
    record = await client.post("/api/v1/health/records", json={
        "record_type": "weight", "value": {"value": 70}, "unit": "kg",
        "measured_at": "2026-12-11T08:00:00+08:00", "idempotency_key": "first-user-weight",
        "confirmed": True,
    })
    assert record.status_code == 201

    second_user = User(id=uuid4(), auth_subject="second-test-user")
    async with test_session_factory() as session:
        session.add(second_user)
        await session.commit()
    authenticated_user = second_user

    async def override_user() -> User:
        return authenticated_user

    app.dependency_overrides[get_current_user] = override_user
    assert (await client.get(f"/api/v1/conversations/{conversation_id}")).status_code == 404
    assert (await client.get(f"/api/v1/agent/runs/{run_id}")).status_code == 404
    assert (await client.get(f"/api/v1/agent/runs/{run_id}/events")).status_code == 404
    assert (await client.post(f"/api/v1/agent/runs/{run_id}/cancel")).status_code == 404
    assert (await client.post(f"/api/v1/agent/runs/{run_id}/resume", json={"message": "hello"})).status_code == 404
    assert (await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation_id, "message": "hello", "stream": False,
    })).status_code == 404
    assert (await client.get("/api/v1/health/profile")).json()["confirmed_fields"] == {}
    assert (await client.get("/api/v1/health/records")).json() == []
    trend = await client.get("/api/v1/health/trends?metric=weight")
    assert trend.json()["sample_count"] == 0

    second_record = await client.post("/api/v1/health/records", json={
        "record_type": "weight", "value": {"value": 55}, "unit": "kg",
        "measured_at": "2026-12-11T08:00:00+08:00", "idempotency_key": "second-user-weight",
        "confirmed": True,
    })
    assert second_record.status_code == 201
    authenticated_user = User(id=TEST_USER_ID, auth_subject="test-user")
    assert len((await client.get("/api/v1/health/records")).json()) == 1
    assert (await client.get("/api/v1/health/records")).json()[0]["value"] == {"value": 70.0}


@pytest.mark.asyncio
async def test_streaming_run_returns_accepted_then_replays_ordered_terminal_events(client: AsyncClient) -> None:
    conversation = await client.post("/api/v1/conversations", json={})
    accepted = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation.json()["id"], "message": "你好", "client_request_id": "stream-case",
    })
    assert accepted.status_code == 202
    run_id = accepted.json()["run_id"]
    assert accepted.json()["run_status"] == "QUEUED"
    stream = await client.get(f"/api/v1/agent/runs/{run_id}/events")
    assert stream.status_code == 200
    assert "text/event-stream" in stream.headers["content-type"]
    assert "event: run.started" in stream.text
    assert "event: message.completed" in stream.text
    assert "event: run.completed" in stream.text
    assert "timestamp" in stream.text
    sequence_ids = [int(line[4:]) for line in stream.text.splitlines() if line.startswith("id: ")]
    assert sequence_ids == sorted(set(sequence_ids))
    latest = await client.get(f"/api/v1/agent/runs/{run_id}")
    assert latest.json()["run_status"] == "COMPLETED"


@pytest.mark.asyncio
async def test_waiting_run_event_stream_closes_with_resumable_snapshot(client: AsyncClient) -> None:
    conversation = await client.post("/api/v1/conversations", json={})
    accepted = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation.json()["id"],
        "message": "帮我记录一下睡眠",
        "stream": False,
    })
    assert accepted.json()["run_status"] == "WAITING_FOR_USER"

    stream = await client.get(f"/api/v1/agent/runs/{accepted.json()['run_id']}/events")

    assert "event: clarification.required" in stream.text
    assert "event: run.waiting_for_user" in stream.text
    assert '"status": "WAITING_FOR_USER"' in stream.text


@pytest.mark.asyncio
async def test_durable_run_is_reclaimed_after_worker_lease_expires(
    client: AsyncClient, test_session_factory
) -> None:
    app.state.agent_worker_stop.set()
    app.state.agent_worker_task.cancel()
    await asyncio.gather(app.state.agent_worker_task, return_exceptions=True)

    conversation = await client.post("/api/v1/conversations", json={})
    accepted = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation.json()["id"], "message": "你好",
    })
    run_id = UUID(accepted.json()["run_id"])

    first_claim = await claim_next_run(test_session_factory)
    assert first_claim is not None
    assert first_claim["run_id"] == run_id
    assert await claim_next_run(test_session_factory) is None

    async with test_session_factory() as session:
        run = await session.get(AgentRun, run_id)
        run.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()

    recovered_job = await claim_next_run(test_session_factory)
    assert recovered_job is not None
    assert recovered_job["run_id"] == run_id
    async with test_session_factory() as session:
        run = await session.get(AgentRun, run_id)
        assert run.attempt_count == 2
        recovered = await session.scalar(select(RunEvent).where(
            RunEvent.run_id == run_id, RunEvent.name == "run.recovered",
        ))
        assert recovered is not None

    await execute_run_in_background(
        job=recovered_job, graph=app.state.agent_graph, session_factory=test_session_factory,
    )
    final = await client.get(f"/api/v1/agent/runs/{run_id}")
    assert final.json()["run_status"] == "COMPLETED"


@pytest.mark.asyncio
async def test_retryable_run_errors_use_backoff_and_stop_after_three_attempts(
    client: AsyncClient, test_session_factory, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app.state.agent_worker_stop.set()
    app.state.agent_worker_task.cancel()
    await asyncio.gather(app.state.agent_worker_task, return_exceptions=True)
    monkeypatch.setattr(api_routes.random, "uniform", lambda lower, upper: upper)

    conversation = await client.post("/api/v1/conversations", json={})
    accepted = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation.json()["id"], "message": "你好",
    })
    run_id = UUID(accepted.json()["run_id"])

    class TimedOutGraph:
        async def ainvoke(self, *args, **kwargs):
            raise TimeoutError("temporary upstream timeout")

    for expected_attempt, expected_delay in ((1, 1.25), (2, 2.5)):
        job = await claim_next_run(test_session_factory)
        assert job is not None
        await execute_run_in_background(
            job=job, graph=TimedOutGraph(), session_factory=test_session_factory,
        )
        async with test_session_factory() as session:
            run = await session.get(AgentRun, run_id)
            assert run.status == "QUEUED"
            assert run.attempt_count == expected_attempt
            assert run.available_at is not None
            available_at = run.available_at
            if available_at.tzinfo is None:
                available_at = available_at.replace(tzinfo=UTC)
            assert available_at >= datetime.now(UTC) + timedelta(seconds=expected_delay - 0.05)
            retry_event = await session.scalar(select(RunEvent).where(
                RunEvent.run_id == run_id,
                RunEvent.name == "run.retrying",
            ).order_by(RunEvent.sequence.desc()))
            assert retry_event.data["retry_delay_seconds"] == expected_delay
        assert await claim_next_run(test_session_factory) is None
        async with test_session_factory() as session:
            run = await session.get(AgentRun, run_id)
            run.available_at = datetime.now(UTC) - timedelta(seconds=1)
            await session.commit()

    final_job = await claim_next_run(test_session_factory)
    assert final_job is not None
    await execute_run_in_background(
        job=final_job, graph=TimedOutGraph(), session_factory=test_session_factory,
    )
    async with test_session_factory() as session:
        failed_run = await session.get(AgentRun, run_id)
        assert failed_run.status == "FAILED"
        assert failed_run.attempt_count == 3
        assert failed_run.available_at is None
    assert await claim_next_run(test_session_factory) is None


@pytest.mark.asyncio
async def test_streaming_idempotent_retry_returns_original_active_run(client: AsyncClient) -> None:
    conversation = await client.post("/api/v1/conversations", json={})
    body = {"conversation_id": conversation.json()["id"], "message": "你好", "client_request_id": "retry-stream"}
    first = await client.post("/api/v1/agent/runs", json=body)
    retry = await client.post("/api/v1/agent/runs", json=body)
    assert first.status_code == retry.status_code == 202
    assert first.json()["run_id"] == retry.json()["run_id"]


@pytest.mark.asyncio
async def test_streaming_run_can_be_cancelled_without_late_completion_overwrite(client: AsyncClient) -> None:
    gate = asyncio.Event()

    class DelayedGraph:
        async def ainvoke(self, *args, **kwargs):
            await gate.wait()
            return {
                "run_status": "COMPLETED", "intent": "CHITCHAT", "risk_level": "L0",
                "response": "too late", "citations": [], "evidence": [],
            }

    app.state.agent_graph = DelayedGraph()
    conversation = await client.post("/api/v1/conversations", json={})
    accepted = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation.json()["id"], "message": "你好",
    })
    run_id = accepted.json()["run_id"]
    cancelled = await client.post(f"/api/v1/agent/runs/{run_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["run_status"] == "CANCELLED"
    gate.set()
    await asyncio.sleep(0.05)
    final = await client.get(f"/api/v1/agent/runs/{run_id}")
    assert final.json()["run_status"] == "CANCELLED"
    assert final.json()["response"] is None


@pytest.mark.asyncio
async def test_knowledge_answer_uses_validated_evidence_and_persists_replay_events(
    client: AsyncClient, test_session_factory
) -> None:
    async with test_session_factory() as session:
        document = KnowledgeDocument(
            title="血压术语", source_uri="https://example.test/bp", publisher="Test Publisher",
            version="v1", content_hash="0" * 64, status="PUBLISHED",
        )
        session.add(document)
        await session.flush()
        parent = KnowledgeChunk(document_id=document.id, chunk_index=0, section_path="术语",
                                content="血压包含收缩压和舒张压。")
        session.add(parent)
        await session.flush()
        session.add(KnowledgeChunk(document_id=document.id, parent_chunk_id=parent.id, chunk_index=1,
                                   section_path="术语", content="血压包含收缩压和舒张压。"))
        await session.commit()

    created = await client.post("/api/v1/conversations", json={})
    accepted = await client.post("/api/v1/agent/runs", json={
        "conversation_id": created.json()["id"], "message": "血压包含什么数值？",
    })
    assert accepted.status_code == 202
    run_id = accepted.json()["run_id"]
    stream = await client.get(f"/api/v1/agent/runs/{run_id}/events")
    assert "event: evidence.ready" in stream.text
    assert "event: message.delta" in stream.text
    result = await client.get(f"/api/v1/agent/runs/{run_id}")
    assert result.status_code == 200
    payload = result.json()
    assert payload["retrieval_mode"] == "keyword"
    assert payload["evidence_status"] == "PARTIAL"
    assert len(payload["citations"]) == 1
    assert payload["citations"][0]["evidence_id"] == payload["claims"][0]["evidence_ids"][0]

    async with test_session_factory() as session:
        events = list((await session.scalars(
            select(RunEvent).where(RunEvent.run_id == UUID(payload["run_id"]))
        )).all())
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    replay = await client.get(f"/api/v1/agent/runs/{payload['run_id']}/events", headers={"Last-Event-ID": "2"})
    assert "id: 3" in replay.text
    assert "evidence.ready" in replay.text


@pytest.mark.asyncio
async def test_real_answer_contract_runs_through_agent_and_persists_safe_trace(
    client: AsyncClient,
    test_session_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.knowledge.answer as answer_module

    monkeypatch.setenv("MODEL_PROVIDER", "openai-compatible")
    monkeypatch.setenv("MODEL_BASE_URL", "https://provider.example/v1")
    monkeypatch.setenv("MODEL_API_KEY", "test-only-key")
    monkeypatch.setenv("MODEL_NAME", "test-model")
    answer_module.get_settings.cache_clear()

    class FakeModelClient:
        def __init__(self) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        async def create(self, **kwargs):
            request_data = json.loads(kwargs["messages"][1]["content"])
            evidence = request_data["evidence"][0]
            claim = "血压测量应在安静状态下进行。"
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({
                    "answer": claim,
                    "claims": [{"text": claim, "evidence": [{
                        "evidence_id": evidence["evidence_id"],
                        "supporting_quote": evidence["content"],
                    }]}],
                    "uncertainties": [],
                    "follow_up_questions": [],
                    "evidence_status": "SUPPORTED",
                }, ensure_ascii=False)))],
                usage=SimpleNamespace(
                    prompt_tokens=20,
                    completion_tokens=10,
                    model_dump=lambda: {"prompt_tokens": 20, "completion_tokens": 10},
                ),
            )

        async def close(self) -> None:
            return None

    monkeypatch.setattr(answer_module, "create_model_client", FakeModelClient)

    async with test_session_factory() as session:
        document = KnowledgeDocument(
            title="血压测量", source_uri="https://example.test/bp", publisher="Test Publisher",
            version="v1", content_hash="1" * 64, status="PUBLISHED",
        )
        session.add(document)
        await session.flush()
        parent = KnowledgeChunk(document_id=document.id, chunk_index=0, section_path="测量",
                                content="血压测量应在安静状态下进行。")
        session.add(parent)
        await session.flush()
        session.add(KnowledgeChunk(document_id=document.id, parent_chunk_id=parent.id, chunk_index=1,
                                   section_path="测量", content="血压测量应在安静状态下进行。"))
        await session.commit()

    conversation = await client.post("/api/v1/conversations", json={})
    response = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation.json()["id"],
        "message": "血压测量需要注意什么？",
        "stream": False,
    })

    assert response.status_code == 201
    assert response.json()["generation_mode"] == "model_generated"
    assert response.json()["claims"][0]["support_level"] == "QUOTE_VERIFIED"
    assert response.json()["evidence_status"] == "PARTIAL"
    assert response.json()["model_latency_ms"] >= 0
    assert response.json()["token_usage"]["prompt_tokens"] == 20
    trace = await client.get(f"/api/v1/agent/runs/{response.json()['run_id']}")
    events = trace.json()["events"]
    names = [event["name"] for event in events]
    assert "llm.call.started" in names
    assert "llm.call.completed" in names
    assert "answer.validation.completed" in names
    assert "answer.safety.completed" in names
    assert "test-only-key" not in trace.text
    assert "conversation_context" not in trace.text


@pytest.mark.asyncio
async def test_recent_context_obeys_message_and_character_limits(
    client: AsyncClient,
    test_session_factory,
) -> None:
    created = await client.post("/api/v1/conversations", json={})
    conversation_id = UUID(created.json()["id"])
    current_message_id = uuid4()
    timestamp = datetime.now(UTC)
    async with test_session_factory() as session:
        for index in range(4):
            session.add(Message(
                id=uuid4(),
                conversation_id=conversation_id,
                user_id=TEST_USER_ID,
                role="USER" if index % 2 == 0 else "ASSISTANT",
                content=f"history-{index}-" + ("x" * 1088),
                created_at=timestamp + timedelta(seconds=index),
            ))
        session.add(Message(
            id=current_message_id,
            conversation_id=conversation_id,
            user_id=TEST_USER_ID,
            role="USER",
            content="this turn is passed separately and must not be copied into history",
            created_at=timestamp + timedelta(seconds=5),
        ))
        await session.commit()
        loaded = await load_recent_conversation_context(
            session, TEST_USER_ID, str(conversation_id), current_message_id,
        )

    assert len(loaded) == 3
    assert sum(len(message["content"]) for message in loaded) <= 4000
    assert [message["content"].split("-", maxsplit=2)[1] for message in loaded] == ["1", "2", "3"]
    assert all("this turn is passed separately" not in message["content"] for message in loaded)


def test_rate_limit_errors_use_bounded_worker_retry_classification() -> None:
    from openai import RateLimitError

    request = Request("POST", "https://provider.example/v1/chat/completions")
    error = RateLimitError("rate limited", response=Response(429, request=request), body={})

    assert is_retryable_run_error(error)
    assert run_error_code(error) == "MODEL_RATE_LIMITED"


@pytest.mark.asyncio
async def test_opt_in_real_model_knowledge_run(
    client: AsyncClient,
    test_session_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.getenv("VITAAGENT_RUN_REAL_LLM_TESTS") != "1":
        pytest.skip("set VITAAGENT_RUN_REAL_LLM_TESTS=1 to run one configured real-model request")

    from app.core.config import get_settings

    for name in ("MODEL_PROVIDER", "MODEL_BASE_URL", "MODEL_API_KEY", "MODEL_NAME"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    settings = get_settings()
    if settings.model_provider != "openai-compatible" or not all((
        settings.model_base_url, settings.model_api_key, settings.model_name,
    )):
        pytest.skip("local OpenAI-compatible model settings are not available")

    async with test_session_factory() as session:
        document = KnowledgeDocument(
            title="血压测量基础", source_uri="https://example.test/bp-real-pilot",
            publisher="VitaAgent synthetic integration fixture", version="test-v1",
            content_hash="2" * 64, status="PUBLISHED",
        )
        session.add(document)
        await session.flush()
        parent = KnowledgeChunk(
            document_id=document.id, chunk_index=0, section_path="测量准备",
            content="血压测量前应安静休息，并在安静状态下进行测量。",
        )
        session.add(parent)
        await session.flush()
        session.add(KnowledgeChunk(
            document_id=document.id, parent_chunk_id=parent.id, chunk_index=1,
            section_path="测量准备", content="血压测量前应安静休息，并在安静状态下进行测量。",
        ))
        await session.commit()

    conversation = await client.post("/api/v1/conversations", json={})
    response = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation.json()["id"],
        "message": "测量血压前需要注意什么？",
        "stream": False,
    })
    assert response.status_code == 201
    payload = response.json()
    assert payload["run_status"] == "COMPLETED"
    trace = await client.get(f"/api/v1/agent/runs/{payload['run_id']}")
    trace_payload = trace.json()
    assert payload["generation_mode"] == "model_generated", {
        "warnings": payload.get("warnings"),
        "model_error_code": payload.get("model_error_code"),
        "validation_event": next((
            event["data"] for event in trace_payload["events"]
            if event["name"] == "answer.validation.completed"
        ), None),
    }
    assert payload["claims"]
    assert payload["citations"]
    assert trace_payload["model_name"] == settings.model_name
    assert trace_payload["model_latency_ms"] > 0
    assert trace_payload["token_usage"]
    event_names = [event["name"] for event in trace_payload["events"]]
    assert "llm.call.completed" in event_names
    assert "answer.validation.completed" in event_names
    assert "answer.safety.completed" in event_names
    assert settings.model_api_key.get_secret_value() not in trace.text
    print(json.dumps({
        "provider": settings.model_provider,
        "model_name": settings.model_name,
        "run_id": payload["run_id"],
        "trace_id": payload["trace_id"],
        "prompt_version": payload["prompt_version"],
        "response": payload["response"],
        "evidence": trace_payload["evidence"],
        "claims": payload["claims"],
        "citation_count": len(payload["citations"]),
        "latency_ms": payload["model_latency_ms"],
        "token_usage": payload["token_usage"],
        "checks": "Agent Run completed with model generation, quote validation, output safety and persisted Trace",
    }, ensure_ascii=False))


@pytest.mark.asyncio
async def test_resume_accepts_legacy_run_metadata_without_state_schema_version(
    client: AsyncClient, test_session_factory,
) -> None:
    created = await client.post("/api/v1/conversations", json={})
    pending = await client.post("/api/v1/agent/runs", json={
        "conversation_id": created.json()["id"], "message": "帮我记录一下体重", "stream": False,
    })
    run_id = UUID(pending.json()["run_id"])
    async with test_session_factory() as session:
        run = await session.get(AgentRun, run_id)
        assert run.metadata_json["state_schema_version"] == 1
        run.metadata_json = {key: value for key, value in run.metadata_json.items() if key != "state_schema_version"}
        await session.commit()

    resumed = await client.post(f"/api/v1/agent/runs/{pending.json()['run_id']}/resume",
                                json={"message": "取消，不要保存"})
    assert resumed.status_code == 200
    assert resumed.json()["run_status"] == "CANCELLED"
    assert resumed.json()["state_schema_version"] == 1


@pytest.mark.asyncio
async def test_resume_rejects_unknown_state_schema_version_without_mutating_run(
    client: AsyncClient, test_session_factory,
) -> None:
    created = await client.post("/api/v1/conversations", json={})
    pending = await client.post("/api/v1/agent/runs", json={
        "conversation_id": created.json()["id"], "message": "帮我记录一下体重", "stream": False,
    })
    run_id = UUID(pending.json()["run_id"])
    async with test_session_factory() as session:
        run = await session.get(AgentRun, run_id)
        run.metadata_json = {**run.metadata_json, "state_schema_version": 999}
        await session.commit()

    resumed = await client.post(f"/api/v1/agent/runs/{run_id}/resume", json={"message": "取消，不要保存"})

    assert resumed.status_code == 409
    assert resumed.json()["detail"] == "run state schema version is not supported"
    latest = await client.get(f"/api/v1/agent/runs/{run_id}")
    assert latest.json()["run_status"] == "WAITING_FOR_USER"
    conversation = await client.get(f"/api/v1/conversations/{created.json()['id']}")
    assert len(conversation.json()["messages"]) == 2


@pytest.mark.asyncio
async def test_resume_routes_new_urgent_signal_before_requesting_record_fields(client: AsyncClient) -> None:
    created = await client.post("/api/v1/conversations", json={})
    pending = await client.post("/api/v1/agent/runs", json={
        "conversation_id": created.json()["id"], "message": "帮我记录一下体重", "stream": False,
    })
    resumed = await client.post(f"/api/v1/agent/runs/{pending.json()['run_id']}/resume",
                                json={"message": "我现在胸痛"})
    assert resumed.status_code == 200
    assert resumed.json()["run_status"] == "COMPLETED"
    assert "急救" in resumed.json()["response"]
    assert (await client.get("/api/v1/health/records?record_type=weight")).json() == []


@pytest.mark.asyncio
async def test_record_slot_filling_survives_multiple_resume_rounds(client: AsyncClient) -> None:
    created = await client.post("/api/v1/conversations", json={})
    pending = await client.post("/api/v1/agent/runs", json={
        "conversation_id": created.json()["id"], "message": "帮我记录一下体重", "stream": False,
    })
    run_id = pending.json()["run_id"]
    first_resume = await client.post(f"/api/v1/agent/runs/{run_id}/resume", json={"message": "70 kg"})
    assert first_resume.status_code == 200
    assert first_resume.json()["run_status"] == "WAITING_FOR_USER"
    second_resume = await client.post(f"/api/v1/agent/runs/{run_id}/resume", json={
        "message": "2026-12-11T08:00:00+08:00",
    })
    assert second_resume.status_code == 200
    assert second_resume.json()["run_status"] == "WAITING_FOR_USER"
    final_resume = await client.post(f"/api/v1/agent/runs/{run_id}/resume", json={"message": "确认保存"})
    assert final_resume.status_code == 200
    assert final_resume.json()["run_status"] == "COMPLETED"
    assert (await client.get("/api/v1/health/records?record_type=weight")).json()[0]["value"] == {"value": 70.0}


def test_agent_routing_distinguishes_health_questions_from_record_requests() -> None:
    assert classify_intent("什么是血压？") == "KNOWLEDGE_QA"
    assert classify_intent("帮我记录一下体重") == "RECORD_WRITE"


def test_agent_safety_routes_urgent_symptoms_before_intent() -> None:
    state = create_agent_graph().invoke(
        {
            "user_id": "test-user",
            "conversation_id": "test-conversation",
            "thread_id": "test-thread",
            "run_id": "test-run",
            "trace_id": "test-trace",
            "user_input": "I have chest pain",
        },
        config={"configurable": {"thread_id": "test-thread"}},
    )
    assert state["safety_decision"] == "REFER"
    assert state["risk_tags"] == ["POTENTIAL_URGENT_SYMPTOM"]


@pytest.mark.asyncio
async def test_health_record_confirmation_idempotency_and_trend(client: AsyncClient) -> None:
    payload = {
        "record_type": "weight",
        "value": {"value": 71.2},
        "unit": "kg",
        "measured_at": "2026-12-11T08:00:00+08:00",
        "idempotency_key": "weight-test-key",
    }
    unconfirmed = await client.post("/api/v1/health/records", json=payload)
    assert unconfirmed.status_code == 422

    payload["confirmed"] = True
    created = await client.post("/api/v1/health/records", json=payload)
    repeated = await client.post("/api/v1/health/records", json=payload)
    assert created.status_code == repeated.status_code == 201
    assert created.json()["id"] == repeated.json()["id"]

    conflicting_payload = {**payload, "value": {"value": 72.0}}
    conflict = await client.post("/api/v1/health/records", json=conflicting_payload)
    assert conflict.status_code == 409

    records = await client.get("/api/v1/health/records?record_type=weight")
    assert len(records.json()) == 1
    trend = await client.get("/api/v1/health/trends?metric=weight")
    assert trend.json()["sample_count"] == 1
    assert trend.json()["statistics"]["mean"] == 71.2


@pytest.mark.asyncio
async def test_agent_record_write_pauses_then_saves_only_after_confirmation(
    client: AsyncClient, test_session_factory
) -> None:
    created = await client.post("/api/v1/conversations", json={"title": "record confirmation"})
    conversation_id = created.json()["id"]
    pending = await client.post(
        "/api/v1/agent/runs",
        json={
            "conversation_id": conversation_id,
            "message": "帮我记录一下体重 70 kg，测量时间 2026-12-11T08:00:00+08:00",
            "stream": False,
        },
    )
    assert pending.status_code == 201
    pending_run = pending.json()
    assert pending_run["run_status"] == "WAITING_FOR_USER"
    assert pending_run["awaiting_user_confirmation"] is True
    assert "70.0 kg" in pending_run["response"]
    assert (await client.get("/api/v1/health/records?record_type=weight")).json() == []

    resumed = await client.post(
        f"/api/v1/agent/runs/{pending_run['run_id']}/resume",
        json={"message": "确认保存"},
    )
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["run_status"] == "COMPLETED"
    records = await client.get("/api/v1/health/records?record_type=weight")
    assert len(records.json()) == 1
    assert records.json()[0]["value"] == {"value": 70.0}
    async with test_session_factory() as session:
        audit_rows = list((await session.scalars(select(ToolInvocation))).all())
    assert len(audit_rows) == 1
    assert audit_rows[0].tool_name == "record_health_record"
    assert audit_rows[0].succeeded is True
    assert len(audit_rows[0].input_hash) == 64
    trace = (await client.get(f"/api/v1/agent/runs/{pending_run['run_id']}")).json()
    completed_tool_events = [event for event in trace["events"] if event["name"] == "tool.completed"]
    assert completed_tool_events[-1]["data"]["tool_name"] == "record_health_record"
    assert completed_tool_events[-1]["data"]["arguments"] == {
        "record_type": "weight", "value": {"value": 70.0}, "unit": "kg",
        "measured_at": "2026-12-11T08:00:00+08:00", "confirmed": True,
    }


def test_record_parser_accepts_timestamp_immediately_after_chinese_text() -> None:
    parsed = parse_record_candidate("帮我记录睡眠。\n睡了7小时，结束时间2026-12-11T07:00:00+08:00，确认保存。")
    assert parsed["measured_at"].isoformat() == "2026-12-11T07:00:00+08:00"


@pytest.mark.asyncio
async def test_sleep_record_response_preserves_timestamp_offset_and_duration(client: AsyncClient) -> None:
    conversation = await client.post("/api/v1/conversations", json={"title": "sleep timestamp"})
    result = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation.json()["id"],
        "message": "帮我记录睡眠。睡了7小时，结束时间2026-12-11T07:00:00+08:00，确认保存。",
        "stream": False,
    })

    assert result.status_code == 201, result.text
    assert result.json()["run_status"] == "COMPLETED"
    assert "420 分钟" in result.json()["response"]
    assert "2026-12-11T07:00:00+08:00" in result.json()["response"]
    records = await client.get("/api/v1/health/records?record_type=sleep")
    stored_measured_at = datetime.fromisoformat(records.json()[0]["measured_at"])
    if stored_measured_at.tzinfo is None:
        stored_measured_at = stored_measured_at.replace(tzinfo=UTC)
    assert stored_measured_at == datetime(2026, 12, 10, 23, tzinfo=UTC)


@pytest.mark.asyncio
async def test_agent_trend_and_record_queries_use_scoped_tools(client: AsyncClient) -> None:
    saved = await client.post(
        "/api/v1/health/records",
        json={
            "record_type": "weight",
            "value": {"value": 68.5},
            "unit": "kg",
            "measured_at": "2026-12-11T09:00:00+08:00",
            "idempotency_key": "agent-tool-query-test",
            "confirmed": True,
        },
    )
    assert saved.status_code == 201
    created = await client.post("/api/v1/conversations", json={"title": "tool query"})
    conversation_id = created.json()["id"]

    trend = await client.post(
        "/api/v1/agent/runs",
        json={"conversation_id": conversation_id, "message": "体重趋势", "stream": False},
    )
    assert trend.json()["intent"] == "TREND_ANALYSIS"
    assert "1 条weight记录" in trend.json()["response"]

    records = await client.post(
        "/api/v1/agent/runs",
        json={"conversation_id": conversation_id, "message": "查看我的体重记录", "stream": False},
    )
    assert records.json()["intent"] == "PROFILE_QUERY"
    assert "1 条匹配" in records.json()["response"]


@pytest.mark.asyncio
async def test_agent_trend_filters_records_to_the_requested_relative_range(client: AsyncClient) -> None:
    now = datetime.now(UTC)
    for days_ago, value in ((31, 75), (14, 70), (1, 68)):
        created = await client.post("/api/v1/health/records", json={
            "record_type": "weight", "value": {"value": value}, "unit": "kg",
            "measured_at": (now - timedelta(days=days_ago)).isoformat(),
            "idempotency_key": f"relative-trend-{days_ago}", "confirmed": True,
        })
        assert created.status_code == 201

    conversation = await client.post("/api/v1/conversations", json={})
    result = await client.post("/api/v1/agent/runs", json={
        "conversation_id": conversation.json()["id"],
        "message": "我最近一个月的体重有什么变化？", "stream": False,
    })
    assert result.status_code == 201
    assert "找到 2 条weight记录" in result.json()["response"]
    assert "平均值 69.0 kg" in result.json()["response"]

    trace = await client.get(f"/api/v1/agent/runs/{result.json()['run_id']}")
    trend_call = next(event for event in trace.json()["events"] if event["name"] == "tool.started")
    start = datetime.fromisoformat(trend_call["data"]["arguments"]["start"])
    end = datetime.fromisoformat(trend_call["data"]["arguments"]["end"])
    assert start.tzinfo is not None and end.tzinfo is not None
    assert (end - start).total_seconds() == 30 * 24 * 60 * 60
    assert end >= now


@pytest.mark.asyncio
async def test_weight_trend_reports_missing_values_and_sample_outliers(
    client: AsyncClient, test_session_factory,
) -> None:
    now = datetime.now(UTC)
    saved = {}
    for index, value in enumerate((69, 70, 71, 72, 150)):
        response = await client.post("/api/v1/health/records", json={
            "record_type": "weight", "value": {"value": value}, "unit": "kg",
            "measured_at": (now - timedelta(days=5 - index)).isoformat(),
            "idempotency_key": f"weight-quality-{index}", "confirmed": True,
        })
        assert response.status_code == 201
        saved[value] = response.json()

    async with test_session_factory() as session:
        session.add(HealthRecord(
            user_id=TEST_USER_ID, record_type="weight", value_json={}, unit="kg",
            measured_at=now - timedelta(days=6), source="LEGACY_IMPORT", idempotency_key="legacy-empty-weight",
        ))
        await session.commit()

    trend = await client.get("/api/v1/health/trends?metric=weight")
    assert trend.status_code == 200
    quality = trend.json()["data_quality"]
    assert trend.json()["sample_count"] == 6
    assert trend.json()["numeric_sample_count"] == 5
    assert quality["missing_value_count"] == 1
    assert quality["outlier_record_ids"] == [saved[150]["id"]]
    assert any("no usable numeric value" in warning for warning in quality["warnings"])


@pytest.mark.asyncio
async def test_weight_trend_does_not_aggregate_mixed_or_missing_units(
    client: AsyncClient, test_session_factory,
) -> None:
    now = datetime.now(UTC)
    for index, unit in enumerate(("kg", "lb")):
        response = await client.post("/api/v1/health/records", json={
            "record_type": "weight", "value": {"value": 70}, "unit": unit,
            "measured_at": (now - timedelta(days=index)).isoformat(),
            "idempotency_key": f"mixed-unit-trend-{unit}", "confirmed": True,
        })
        assert response.status_code == 201
    async with test_session_factory() as session:
        session.add(HealthRecord(
            user_id=TEST_USER_ID, record_type="weight", value_json={"value": 68}, unit=None,
            measured_at=now - timedelta(days=2), source="LEGACY_IMPORT", idempotency_key="legacy-unitless-weight",
        ))
        await session.commit()

    trend = await client.get("/api/v1/health/trends?metric=weight")
    assert trend.json()["sample_count"] == 3
    assert trend.json()["statistics"] == {"min": None, "max": None, "mean": None, "delta": None}
    assert trend.json()["data_quality"]["missing_unit_count"] == 1
    assert any("mixed units" in warning for warning in trend.json()["data_quality"]["warnings"])


def test_parse_trend_range_handles_calendar_periods_and_open_ended_queries() -> None:
    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    month_start, month_end = parse_trend_range("上个月体重趋势", now=now)
    assert month_start == datetime(2026, 11, 1, tzinfo=UTC)
    assert month_end == datetime(2026, 11, 30, 23, 59, 59, 999999, tzinfo=UTC)

    start, end = parse_trend_range("今年的睡眠变化", now=now)
    assert start == datetime(2026, 1, 1, tzinfo=UTC)
    assert end == now
    assert parse_trend_range("体重趋势", now=now) == (None, None)


@pytest.mark.asyncio
async def test_agent_record_write_can_be_cancelled_without_side_effect(client: AsyncClient) -> None:
    created = await client.post("/api/v1/conversations", json={"title": "cancel record"})
    pending = await client.post(
        "/api/v1/agent/runs",
        json={"conversation_id": created.json()["id"], "message": "帮我记录一下体重", "stream": False},
    )
    assert pending.json()["run_status"] == "WAITING_FOR_USER"

    cancelled = await client.post(
        f"/api/v1/agent/runs/{pending.json()['run_id']}/resume",
        json={"message": "取消，不要保存"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["run_status"] == "CANCELLED"
    assert (await client.get("/api/v1/health/records?record_type=weight")).json() == []
