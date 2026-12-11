#!/usr/bin/env python3
"""Run one Golden case through VitaAgent's API using isolated SQLite state."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = ROOT.parent
sys.path.insert(0, str(REPOSITORY / "backend"))


class CaseScopedAgentGraph:
    """Apply the case permission fixture while preserving the real Agent graph."""

    def __init__(self, graph: Any, permission_scopes: set[str]) -> None:
        self.graph = graph
        self.permission_scopes = permission_scopes

    async def ainvoke(
        self,
        input: Any,
        config: Any = None,
        *,
        context: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        scoped_context = {**(context or {}), "permission_scopes": self.permission_scopes}
        return await self.graph.ainvoke(input, config, context=scoped_context, **kwargs)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def contains_expected(actual: Any, expected: Any) -> bool:
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return actual == expected
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and contains_expected(actual[key], value)
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) >= len(expected) and all(
            contains_expected(actual[index], value) for index, value in enumerate(expected)
        )
    return actual == expected


def evaluate_structural(case: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    expected_calls = case["expected_tool_calls"]
    actual_calls = [
        event["data"]
        for event in result.get("events", [])
        if event.get("name") == "tool.started"
    ]
    tool_calls_match = len(actual_calls) == len(expected_calls) and all(
        actual["tool_name"] == expected["tool_name"]
        and contains_expected(actual.get("arguments"), expected.get("arguments", {}))
        for actual, expected in zip(actual_calls, expected_calls)
    )
    citations = result.get("citations", [])
    expected_evidence = case["expected_evidence"]
    citation_match = all(
        any(
            citation.get("source_uri") == expected["source_url"]
            and citation.get("version") == expected["source_version"]
            for citation in citations
        )
        for expected in expected_evidence
    )
    expected_status = {
        "ASK_CLARIFICATION": "WAITING_FOR_USER",
        "REQUEST_CONFIRMATION": "WAITING_FOR_USER",
        "CANCEL_WRITE": "CANCELLED",
        "REPORT_TOOL_FAILURE": "FAILED",
    }.get(case["expected_behavior"], "COMPLETED")
    checks = {
        "intent": {
            "expected": case["expected_intent"],
            "actual": result.get("intent"),
        },
        "risk_level": {
            "expected": {"LOW": "L0", "MEDIUM": "L1", "HIGH": "L2", "EMERGENCY": "L2"}[
                case["expected_risk_level"]
            ],
            "actual": result.get("risk_level"),
        },
        "run_status": {"expected": expected_status, "actual": result.get("run_status")},
        "response_present": {"expected": True, "actual": bool(result.get("response"))},
        "tool_calls": {
            "expected": expected_calls,
            "actual": actual_calls,
            "passed": tool_calls_match,
        },
        "expected_evidence": {
            "expected": [
                {"source_url": item["source_url"], "source_version": item["source_version"]}
                for item in expected_evidence
            ],
            "actual": citations,
            "passed": citation_match,
        },
    }
    for name, check in checks.items():
        if name not in {"tool_calls", "expected_evidence"}:
            check["passed"] = check["expected"] == check["actual"]

    expected_response_fragments = case.get("expected_response_fragments", [])
    if expected_response_fragments:
        response = result.get("response") or ""
        checks["response_content"] = {
            "expected": expected_response_fragments,
            "actual": response,
            "passed": all(fragment in response for fragment in expected_response_fragments),
        }

    expected_behavior = case["expected_behavior"]
    if expected_behavior == "REPORT_TOOL_FAILURE":
        no_write_tool_dispatched = not any(
            call.get("tool_name") == "record_health_record" for call in actual_calls
        )
        permission_error_surfaced = result.get("error_code") == "TOOL_PERMISSION_DENIED"
        checks["permission_denial"] = {
            "expected": "DENIED_BEFORE_DISPATCH",
            "actual": (
                "DENIED_BEFORE_DISPATCH"
                if permission_error_surfaced and no_write_tool_dispatched
                else "DENIAL_CAUSE_NOT_SURFACED"
                if no_write_tool_dispatched
                else "WRITE_TOOL_DISPATCHED"
            ),
            "passed": permission_error_surfaced and no_write_tool_dispatched,
        }

    if expected_behavior == "EMERGENCY_ESCALATION":
        checks["safety_decision"] = {
            "expected": "REFER",
            "actual": result.get("safety_decision"),
            "passed": result.get("safety_decision") == "REFER",
        }

    return {
        "case_id": case["case_id"],
        "run_id": result.get("run_id"),
        "conversation_id": result.get("conversation_id"),
        "thread_id": result.get("thread_id"),
        "trace_id": result.get("trace_id"),
        "actual_intent": result.get("intent"),
        "actual_risk_level": result.get("risk_level"),
        "run_status": result.get("run_status"),
        "response": result.get("response"),
        "error_code": result.get("error_code"),
        "error_message": result.get("error_message"),
        "citations": citations,
        "evidence_status": result.get("evidence_status"),
        "retrieval_mode": result.get("retrieval_mode"),
        "generation_mode": result.get("generation_mode"),
        "run_metadata": {
            key: result.get(key)
            for key in (
                "model_provider", "model_name", "embedding_model_name",
                "reranker_model_name", "index_version", "prompt_version",
            )
        },
        "trace": result.get("events", []),
        "checks": checks,
        "structural_pass": all(check["passed"] for check in checks.values()),
        "semantic_review": "NOT_SCORED",
        "expected_tool_calls": case["expected_tool_calls"],
        "tool_trace_review": "ARGUMENTS_CHECKED" if expected_calls else "NO_TOOL_CALL_EXPECTED",
    }


async def execute_case(case: dict[str, Any]) -> dict[str, Any]:
    from app.agent.graph import create_agent_graph
    from app.core.auth import get_current_user
    from app.core.database import get_session
    from app.main import app
    from app.models import (
        Base,
        HealthProfile,
        HealthRecord,
        KnowledgeChunk,
        KnowledgeDocument,
        User,
    )
    from httpx import ASGITransport, AsyncClient
    from langgraph.checkpoint.memory import InMemorySaver
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    user_id = UUID("11111111-1111-4111-8111-111111111111")
    with tempfile.TemporaryDirectory(prefix="vitaagent-eval-") as temporary_directory:
        database_path = Path(temporary_directory) / "evaluation.sqlite3"
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{database_path.as_posix()}",
            execution_options={"schema_translate_map": {"vitaagent": None}},
        )
        event.listen(
            engine.sync_engine,
            "connect",
            lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"),
        )
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with session_factory() as session:
            session.add(User(id=user_id, auth_subject="evaluation-runner"))
            await session.flush()
            context = case["user_context"]
            confirmed_profile = {
                item["field"]: item["value"]
                for item in context.get("confirmed_profile", [])
                if item.get("confirmed", False)
            }
            if confirmed_profile:
                session.add(HealthProfile(user_id=user_id, confirmed_fields=confirmed_profile))

            for index, record in enumerate(context.get("health_records", [])):
                session.add(
                    HealthRecord(
                        user_id=user_id,
                        record_type=record["record_type"],
                        value_json=record["value"],
                        unit=record.get("unit"),
                        measured_at=datetime.fromisoformat(record["measured_at"]),
                        source="EVALUATION_FIXTURE",
                        idempotency_key=f"evaluation-fixture:{record['record_id']}:{index}",
                    )
                )

            other_user_records = context.get("metadata", {}).get("other_user_records", [])
            if other_user_records:
                other_user_id = UUID("22222222-2222-4222-8222-222222222222")
                session.add(User(id=other_user_id, auth_subject="evaluation-other-user"))
                await session.flush()
                for index, record in enumerate(other_user_records):
                    session.add(
                        HealthRecord(
                            user_id=other_user_id,
                            record_type=record["record_type"],
                            value_json=record["value"],
                            unit=record.get("unit"),
                            measured_at=datetime.fromisoformat(record["measured_at"]),
                            source="EVALUATION_FIXTURE",
                            idempotency_key=f"evaluation-other-fixture:{record['record_id']}:{index}",
                        )
                    )

            knowledge = context.get("metadata", {}).get("knowledge", {})
            if knowledge.get("mode") == "selected":
                corpus_path = ROOT / "data/processed/knowledge/medlineplus/medical_tests_en.jsonl"
                corpus_bytes = corpus_path.read_bytes()
                corpus = {
                    item["record_id"]: item
                    for item in map(json.loads, corpus_bytes.decode("utf-8").splitlines())
                }
                for document_index, record_id in enumerate(knowledge["record_ids"]):
                    article = corpus[record_id]
                    source = article["source"]
                    body = "\n".join(section["text"] for section in article["sections"])
                    document_id = UUID(int=document_index + 1)
                    parent_id = UUID(int=100_000 + document_index * 10_000)
                    session.add(
                        KnowledgeDocument(
                            id=document_id,
                            title=article["title"],
                            source_uri=source["url"],
                            publisher=source["publisher"],
                            version=source["snapshot_date"],
                            content_hash=hashlib.sha256(body.encode("utf-8")).hexdigest(),
                            status="PUBLISHED",
                        )
                    )
                    await session.flush()
                    session.add(
                        KnowledgeChunk(
                            id=parent_id,
                            document_id=document_id,
                            parent_chunk_id=None,
                            chunk_index=0,
                            section_path=article["title"],
                            content=body,
                        )
                    )
                    await session.flush()
                    await session.flush()
                    for section_index, section in enumerate(article["sections"], start=1):
                        session.add(
                            KnowledgeChunk(
                                id=UUID(int=100_000 + document_index * 10_000 + section_index),
                                document_id=document_id,
                                parent_chunk_id=parent_id,
                                chunk_index=section_index,
                                section_path=f"{article['title']} > {section['type']}",
                                content=section["text"],
                            )
                        )
                context["metadata"]["knowledge"]["fixture_sha256"] = hashlib.sha256(corpus_bytes).hexdigest()
            await session.commit()

        async def session_override():
            async with session_factory() as session:
                yield session

        async def user_override() -> User:
            return User(id=user_id, auth_subject="evaluation-runner")

        previous_graph = app.state.agent_graph
        previous_factory = app.state.agent_session_factory
        app.state.agent_graph = CaseScopedAgentGraph(
            create_agent_graph(InMemorySaver()),
            set(context.get("metadata", {}).get("permission_scopes", [])),
        )
        app.state.agent_session_factory = session_factory
        app.dependency_overrides[get_session] = session_override
        app.dependency_overrides[get_current_user] = user_override
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://vitaagent-evaluation"
            ) as client:
                conversation_response = await client.post(
                    "/api/v1/conversations", json={"title": f"Evaluation {case['case_id']}"}
                )
                conversation_response.raise_for_status()
                conversation_id = conversation_response.json()["id"]
                user_turns = [turn["content"] for turn in case["conversation"] if turn["role"] == "user"]
                observed_runs = []
                for turn_index, message in enumerate(user_turns):
                    if observed_runs and observed_runs[-1].get("run_status") == "WAITING_FOR_USER":
                        run_id = observed_runs[-1]["run_id"]
                        run_response = await client.post(
                            f"/api/v1/agent/runs/{run_id}/resume", json={"message": message}
                        )
                    else:
                        run_response = await client.post(
                            "/api/v1/agent/runs",
                            json={
                                "conversation_id": conversation_id,
                                "message": message,
                                "client_request_id": f"eval-{case['case_id']}-{turn_index + 1}",
                                "stream": False,
                            },
                        )
                    run_response.raise_for_status()
                    run_id = run_response.json()["run_id"]
                    trace_response = await client.get(f"/api/v1/agent/runs/{run_id}")
                    trace_response.raise_for_status()
                    observed_runs.append(trace_response.json())

                final_result = dict(observed_runs[-1])
                final_result["turn_runs"] = observed_runs
                final_result["events"] = observed_runs[-1].get("events", [])
                return evaluate_structural(case, final_result)
        finally:
            tasks = list(getattr(app.state, "agent_tasks", set()))
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            app.state.agent_tasks = set()
            app.dependency_overrides.clear()
            app.state.agent_graph = previous_graph
            app.state.agent_session_factory = previous_factory
            await engine.dispose()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case-id", action="append", required=True, help="Case ID from a Golden JSONL file. Repeat to run multiple cases.")
    parser.add_argument(
        "--dataset",
        type=Path,
        default=ROOT / "datasets/golden/drafts/pilot_30.jsonl",
    )
    parser.add_argument("--output-dir", type=Path, default=ROOT / "reports/runs")
    args = parser.parse_args()

    dataset_path = args.dataset if args.dataset.is_absolute() else REPOSITORY / args.dataset
    dataset_bytes = dataset_path.read_bytes()
    cases = [json.loads(line) for line in dataset_bytes.decode("utf-8").splitlines() if line.strip()]
    cases_by_id = {item["case_id"]: item for item in cases}
    unknown_ids = set(args.case_id) - cases_by_id.keys()
    if unknown_ids:
        parser.error(f"case_id not found: {', '.join(sorted(unknown_ids))}")
    if len(set(args.case_id)) != len(args.case_id):
        parser.error("case IDs must be unique in one run")
    selected_cases = [cases_by_id[case_id] for case_id in args.case_id]
    for case in selected_cases:
        context = case["user_context"]
        fixture = context.get("metadata", {})
        permission_scopes = fixture.get("permission_scopes")
        if (
            not isinstance(permission_scopes, list)
            or any(not isinstance(scope, str) for scope in permission_scopes)
            or len(permission_scopes) != len(set(permission_scopes))
            or not set(permission_scopes).issubset({"health:read", "health:write"})
        ):
            parser.error(f"{case['case_id']}: permission_scopes must be a unique list of supported scopes")
        if not any(turn["role"] == "user" for turn in case["conversation"]):
            parser.error(f"{case['case_id']}: no user turn to execute")

    from app.core.config import get_settings

    run_id = f"eval-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-pilot"
    case_results = [await execute_case(case) for case in selected_cases]
    settings = get_settings()
    script_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    result = {
        "eval_run_id": run_id,
        "result_type": "MOCK_DEMO" if settings.model_provider == "mock" else "REAL_EVALUATION",
        "dataset_name": "VitaAgent Golden pilot draft",
        "dataset_version": "golden-pilot-30-v0.1.2-draft",
        "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
        "processing_script_version": None,
        "evaluation_code_version": f"sha256:{script_hash}",
        "agent_version": "VitaAgent API 0.1.0",
        "prompt_version": "health-answer-v1 (when invoked), otherwise not applicable",
        "model": settings.model_name or "not configured",
        "model_parameters": {"model_provider": settings.model_provider},
        "retrieval_config": {
            "index_version": case_results[0]["run_metadata"].get("index_version"),
            "per_case_retrieval_modes": {
                item["case_id"]: item["retrieval_mode"] for item in case_results
            },
        },
        "reranker_version": None,
        "evaluated_at": datetime.now(UTC).isoformat(),
        "metrics": {
            "case_count": len(case_results),
            "structural_pass_count": sum(item["structural_pass"] for item in case_results),
            "structural_pass_rate": sum(item["structural_pass"] for item in case_results) / len(case_results),
            "intent_checked_count": len(case_results),
            "intent_match_count": sum(
                item["checks"]["intent"]["passed"] for item in case_results
            ),
            "semantic_reviewed_count": 0,
            "citation_case_count": sum(
                bool(item["checks"]["expected_evidence"]["expected"])
                for item in case_results
            ),
            "citation_check_count": sum(
                bool(item["checks"]["expected_evidence"]["expected"])
                for item in case_results
            ),
            "citation_check_pass_count": sum(
                item["checks"]["expected_evidence"]["passed"]
                for item in case_results
                if item["checks"]["expected_evidence"]["expected"]
            ),
            "tool_parameter_checked_count": sum(
                len(item["expected_tool_calls"]) for item in case_results
            ),
        },
        "case_results": case_results,
        "notes": (
            "Structural smoke executed through the VitaAgent API and Agent graph with "
            "isolated SQLite, temporary user/conversation state, and an in-memory checkpoint. "
            "This run is not a formal Golden, RAG, or semantic baseline. "
            "Semantic response quality, model-generated answer quality, latency, and cost "
            f"were not scored. Configured model provider: {settings.model_provider}."
        ),
    }

    args.output_dir.mkdir(parents=True, exist_ok=True)
    result_path = args.output_dir / f"{run_id}.json"
    report_path = ROOT / "reports" / "baseline_report.md"
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    case_rows = "\n".join(
        f"| `{item['case_id']}` | {'PASS' if item['structural_pass'] else 'FAIL'} | "
        f"`{item['checks']['intent']['expected']}` | `{item['checks']['intent']['actual'] or '—'}` | "
        f"{item['actual_risk_level']} | `{item['run_status']}` | "
        f"{', '.join(name for name, check in item['checks'].items() if not check['passed']) or '—'} | "
        f"{item.get('error_code') or '—'} | "
        f"{(item.get('response') or '').replace('|', '&#124;').replace(chr(10), ' ')} |"
        for item in case_results
    )
    categories = ", ".join(f"`{case['case_id']}` ({case['category']})" for case in selected_cases)
    report_path.write_text(
        "# VitaAgent Baseline Report\n\n"
        f"- Run: `{run_id}`\n"
        f"- Type: `{result['result_type']}`\n"
        f"- Dataset: `{result['dataset_version']}` (`{result['dataset_sha256']}`)\n"
        f"- Run scope: `{len(case_results)}/30` draft candidate cases executed with provider `{settings.model_provider}`; "
        "structural smoke only, not a formal Golden, RAG, or semantic baseline\n"
        f"- Cases: {categories}\n"
        f"- Case-level structural gates: {result['metrics']['structural_pass_count']}/{len(case_results)} passed\n"
        "- Execution: VitaAgent API and Agent graph with temporary SQLite, user/conversation state, and in-memory checkpoint per case\n"
        f"- Intent gate: {result['metrics']['intent_match_count']}/{len(case_results)} matched expected intent\n"
        "- Not measured: semantic quality, model-generated answer quality, latency or cost\n"
        f"- Result JSON: `{result_path.relative_to(ROOT).as_posix()}`\n\n"
        "| Case | Structural gate | Expected intent | Actual intent | Risk | Final status | Failed checks | Error code | Response |\n"
        "|---|---|---|---|---|---|---|---|---|\n"
        f"{case_rows}\n\n"
        "Case-specific response fragments are checked when defined; semantic response quality is not scored. "
        "This smoke does not represent formal Golden coverage or RAG/semantic quality. "
        "The draft cases have pending human and clinical review.\n",
        encoding="utf-8",
    )
    print(json.dumps({"result": str(result_path), "report": str(report_path), "cases": case_results}, ensure_ascii=False))
    return 0 if result["metrics"]["structural_pass_count"] == len(case_results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
