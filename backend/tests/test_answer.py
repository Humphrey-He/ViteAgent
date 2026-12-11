import json
from types import SimpleNamespace

import pytest

import app.knowledge.answer as answer_module
from app.knowledge.answer import StructuredAnswer, compose_answer, validate_quotes

SOURCE_ONE = "血压测量应在安静状态下进行，并按照设备说明正确佩戴袖带。"
SOURCE_TWO = "如果测量结果异常，可以在休息后再次测量并记录结果。"


def make_structured_payload(
    *,
    answer: str = "血压测量应在安静状态下进行。",
    claims: list[dict] | None = None,
    uncertainties: list[str] | None = None,
    follow_up_questions: list[str] | None = None,
) -> str:
    return json.dumps({
        "answer": answer,
        "claims": claims if claims is not None else [{
            "text": answer,
            "evidence": [{"evidence_id": "e1", "supporting_quote": SOURCE_ONE}],
        }],
        "uncertainties": uncertainties or [],
        "follow_up_questions": follow_up_questions or [],
        "evidence_status": "SUPPORTED",
    }, ensure_ascii=False)


class FakeClient:
    def __init__(self, content: str | None = None, error: Exception | None = None) -> None:
        self.closed = False
        self.content = content
        self.error = error
        self.request: dict | None = None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create_completion))

    async def create_completion(self, **kwargs: object) -> SimpleNamespace:
        self.request = kwargs
        if self.error:
            raise self.error
        message = SimpleNamespace(content=self.content)
        usage = SimpleNamespace(
            prompt_tokens=21,
            completion_tokens=18,
            model_dump=lambda: {"prompt_tokens": 21, "completion_tokens": 18},
        )
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def retrieval() -> dict:
    return {
        "evidence": [
            {"evidence_id": "e1", "content": SOURCE_ONE},
            {"evidence_id": "e2", "content": SOURCE_TWO},
        ],
        "citations": [
            {"evidence_id": "e1", "title": "血压资料", "source_uri": "https://example.test/bp", "version": "v1"},
            {"evidence_id": "e2", "title": "测量资料", "source_uri": "https://example.test/measure", "version": "v1"},
        ],
        "warnings": [],
        "retrieval_mode": "keyword",
    }


def configure_fake_model(monkeypatch: pytest.MonkeyPatch, client: FakeClient) -> None:
    monkeypatch.setattr(answer_module, "get_settings", lambda: SimpleNamespace(
        model_name="test-model", model_provider="openai-compatible",
    ))
    monkeypatch.setattr(answer_module, "create_model_client", lambda: client)


def test_schema_rejects_extra_fields() -> None:
    with pytest.raises(ValueError):
        StructuredAnswer.model_validate({
            "answer": "足够的回答内容",
            "claims": [],
            "uncertainties": [],
            "follow_up_questions": [],
            "evidence_status": "SUPPORTED",
            "private_extra": "not allowed",
        })


def test_validate_quotes_discards_unknown_ids_and_nonverbatim_support(retrieval: dict) -> None:
    parsed = StructuredAnswer.model_validate({
        "answer": "血压测量应在安静状态下进行。",
        "claims": [
            {"text": "血压测量应在安静状态下进行。", "evidence": [
                {"evidence_id": "unknown", "supporting_quote": SOURCE_ONE},
            ]},
            {"text": "测量结果能直接确诊疾病。", "evidence": [
                {"evidence_id": "e1", "supporting_quote": "测量结果能直接确诊疾病。"},
            ]},
            {"text": "血压测量应在安静状态下进行。", "evidence": [
                {"evidence_id": "e1", "supporting_quote": SOURCE_ONE},
            ]},
        ],
        "uncertainties": [], "follow_up_questions": [], "evidence_status": "SUPPORTED",
    })
    claims = validate_quotes(parsed, retrieval["evidence"])
    assert [claim["text"] for claim in claims] == ["血压测量应在安静状态下进行。"]
    assert [item.evidence_id for item in claims[0]["evidence"]] == ["e1"]


@pytest.mark.asyncio
async def test_compose_answer_generates_claims_from_verified_evidence(
    monkeypatch: pytest.MonkeyPatch, retrieval: dict,
) -> None:
    text = "血压测量应在安静状态下进行。"
    client = FakeClient(make_structured_payload(answer=text))
    configure_fake_model(monkeypatch, client)
    events: list[tuple[str, dict]] = []

    async def emit(name: str, data: dict) -> None:
        events.append((name, data))

    query = "当前完整问题" + ("q" * 4500)
    result = await compose_answer(
        query, retrieval,
        conversation_context=[{"role": "user", "content": "我想了解家庭测量"}],
        emit_event=emit,
    )

    assert result["generation_mode"] == "model_generated"
    assert result["evidence_status"] == "PARTIAL"
    assert result["response"] == text
    assert result["claims"] == [{
        "claim_id": "c1", "text": text, "evidence_ids": ["e1"], "support_level": "QUOTE_VERIFIED",
    }]
    assert [item["evidence_id"] for item in result["citations"]] == ["e1"]
    assert result["token_usage"]["prompt_tokens"] == 21
    assert result["model_latency_ms"] >= 0
    request_data = json.loads(client.request["messages"][1]["content"])
    assert request_data["question"] == query
    assert "conversation_context" in request_data
    assert [name for name, _ in events] == [
        "llm.call.started", "llm.call.completed", "answer.validation.completed", "answer.safety.completed",
    ]
    assert "我想了解家庭测量" not in json.dumps(events, ensure_ascii=False)
    assert client.closed


@pytest.mark.asyncio
async def test_multiple_claims_keep_only_their_real_citations(
    monkeypatch: pytest.MonkeyPatch, retrieval: dict,
) -> None:
    first = "血压测量应在安静状态下进行。"
    second = "异常结果可在休息后再次测量。"
    client = FakeClient(make_structured_payload(
        answer=f"{first}\n{second}",
        claims=[
            {"text": first, "evidence": [{"evidence_id": "e1", "supporting_quote": SOURCE_ONE}]},
            {"text": second, "evidence": [{"evidence_id": "e2", "supporting_quote": SOURCE_TWO}]},
        ],
    ))
    configure_fake_model(monkeypatch, client)

    result = await compose_answer("如何测量？", retrieval)

    assert [claim["evidence_ids"] for claim in result["claims"]] == [["e1"], ["e2"]]
    assert {item["evidence_id"] for item in result["citations"]} == {"e1", "e2"}


@pytest.mark.asyncio
async def test_no_evidence_abstains_without_calling_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(answer_module, "create_model_client", lambda: pytest.fail("model must not be called"))
    result = await compose_answer("问题", {
        "evidence": [], "citations": [], "warnings": [], "retrieval_mode": "keyword",
    })
    assert result["evidence_status"] == "INSUFFICIENT"
    assert result["citations"] == []
    assert result["claims"] == []


@pytest.mark.asyncio
async def test_invalid_claim_is_removed_and_remaining_answer_is_rebuilt(
    monkeypatch: pytest.MonkeyPatch, retrieval: dict,
) -> None:
    good = "血压测量应在安静状态下进行。"
    bad = "测量结果可以直接确诊疾病。"
    client = FakeClient(make_structured_payload(
        answer=f"{good}\n{bad}",
        claims=[
            {"text": good, "evidence": [{"evidence_id": "e1", "supporting_quote": SOURCE_ONE}]},
            {"text": bad, "evidence": [{"evidence_id": "missing", "supporting_quote": "测量结果可以直接确诊疾病。"}]},
        ],
    ))
    configure_fake_model(monkeypatch, client)

    result = await compose_answer("如何测量？", retrieval)

    assert result["response"] == good
    assert len(result["claims"]) == 1
    assert result["evidence_status"] == "PARTIAL"


@pytest.mark.asyncio
async def test_empty_evidence_claims_abstain(monkeypatch: pytest.MonkeyPatch, retrieval: dict) -> None:
    client = FakeClient(make_structured_payload(claims=[], answer=""))
    configure_fake_model(monkeypatch, client)
    result = await compose_answer("没有匹配资料的问题", retrieval)
    assert result["evidence_status"] == "INSUFFICIENT"
    assert result["claims"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("content,error_code", [
    ("not-json", "MODEL_OUTPUT_INVALID"),
    (json.dumps({"answer": ""}), "MODEL_OUTPUT_INVALID"),
    (None, "MODEL_EMPTY_RESPONSE"),
])
async def test_invalid_model_output_is_controlled_and_not_exposed(
    monkeypatch: pytest.MonkeyPatch, retrieval: dict, content: str | None, error_code: str,
) -> None:
    client = FakeClient(content)
    configure_fake_model(monkeypatch, client)
    result = await compose_answer("问题？", retrieval)
    assert result["model_error_code"] == error_code
    assert result["response"] != content
    assert result["claims"] == []
    assert result["citations"] == []


@pytest.mark.asyncio
async def test_unverified_facts_outside_claims_fail_closed(
    monkeypatch: pytest.MonkeyPatch, retrieval: dict,
) -> None:
    client = FakeClient(make_structured_payload(
        answer="血压测量应在安静状态下进行。\n没有任何依据的独立建议。",
        claims=[{"text": "血压测量应在安静状态下进行。", "evidence": [
            {"evidence_id": "e1", "supporting_quote": SOURCE_ONE},
        ]}],
    ))
    configure_fake_model(monkeypatch, client)
    result = await compose_answer("问题？", retrieval)
    assert result["model_error_code"] == "MODEL_UNGROUNDED_ANSWER"
    assert result["claims"] == []
    assert result["citations"] == []


@pytest.mark.asyncio
async def test_generated_medication_instruction_is_blocked(
    monkeypatch: pytest.MonkeyPatch, retrieval: dict,
) -> None:
    instruction = "测量后请停止服用药物。"
    client = FakeClient(make_structured_payload(
        answer=instruction,
        claims=[{"text": instruction, "evidence": [{"evidence_id": "e1", "supporting_quote": SOURCE_ONE}]}],
    ))
    configure_fake_model(monkeypatch, client)
    result = await compose_answer("健康问题", retrieval)
    assert result["generation_mode"] == "safety_blocked"
    assert "停止服用药物" not in result["response"]
    assert result["claims"] == []
    assert result["citations"] == []


@pytest.mark.asyncio
async def test_uncertainty_is_rendered_as_server_controlled_qualification(
    monkeypatch: pytest.MonkeyPatch, retrieval: dict,
) -> None:
    text = "血压测量应在安静状态下进行。"
    client = FakeClient(make_structured_payload(
        answer=text,
        uncertainties=["某些事实可能需要再查证"],
    ))
    configure_fake_model(monkeypatch, client)
    result = await compose_answer("如何测量？", retrieval)
    assert result["evidence_status"] == "PARTIAL"
    assert "现有检索资料无法确认部分细节。" in result["response"]


@pytest.mark.asyncio
async def test_transient_model_errors_propagate_for_durable_run_retry(
    monkeypatch: pytest.MonkeyPatch, retrieval: dict,
) -> None:
    from httpx import Request, Response
    from openai import APIStatusError, RateLimitError

    request = Request("POST", "https://provider.example/v1/chat/completions")
    response = Response(429, request=request)
    error = RateLimitError("rate limited", response=response, body={})
    client = FakeClient(error=error)
    configure_fake_model(monkeypatch, client)

    with pytest.raises(APIStatusError):
        await compose_answer("问题？", retrieval)
    assert client.closed
