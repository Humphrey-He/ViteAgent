import json
from types import SimpleNamespace

import pytest

import app.knowledge.answer as answer_module
from app.knowledge.answer import EvidenceQuote, GroundedSelection, validate_quotes


def test_validate_quotes_discards_unknown_and_nonverbatim_claims() -> None:
    selection = GroundedSelection(quotes=[
        EvidenceQuote(evidence_id="e1", quote="收缩压和舒张压是两项血压读数。"),
        EvidenceQuote(evidence_id="e1", quote="血压读数可以诊断疾病。"),
        EvidenceQuote(evidence_id="unknown", quote="收缩压和舒张压是两项血压读数。"),
        EvidenceQuote(evidence_id="e1", quote="收缩压和舒张压是两项血压读数。"),
    ])
    evidence = [{
        "evidence_id": "e1",
        "content": "收缩压和舒张压是两项血压读数。",
    }]

    quotes = validate_quotes(selection, evidence)

    assert [(quote.evidence_id, quote.quote) for quote in quotes] == [
        ("e1", "收缩压和舒张压是两项血压读数。"),
    ]


@pytest.mark.asyncio
async def test_compose_answer_only_cites_valid_model_selected_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    source_quote = "收缩压和舒张压是两项血压读数。"
    invalid_quote = "这个读数可以单独确诊疾病。"
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({
            "quotes": [
                {"evidence_id": "e1", "quote": source_quote},
                {"evidence_id": "e1", "quote": invalid_quote},
                {"evidence_id": "unrelated", "quote": source_quote},
            ],
        }, ensure_ascii=False)))],
        usage=None,
    )

    class FakeClient:
        def __init__(self) -> None:
            self.closed = False
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create_completion),
            )

        async def create_completion(self, **kwargs: object) -> SimpleNamespace:
            assert kwargs["response_format"] == {"type": "json_object"}
            return completion

        async def close(self) -> None:
            self.closed = True

    client = FakeClient()
    monkeypatch.setattr(answer_module, "get_settings", lambda: SimpleNamespace(
        model_name="test-model", model_provider="openai-compatible",
    ))
    monkeypatch.setattr(answer_module, "create_model_client", lambda: client)
    evidence = [{"evidence_id": "e1", "content": source_quote}]
    retrieval = {
        "evidence": evidence,
        "citations": [{
            "evidence_id": "e1", "title": "血压资料", "source_uri": "https://example.test/bp",
            "version": "test-v1",
        }],
        "warnings": [],
        "retrieval_mode": "keyword",
    }

    result = await answer_module.compose_answer("血压读数包含哪些部分？", retrieval)

    assert result["generation_mode"] == "model_selected_excerpt"
    assert result["evidence_status"] == "PARTIAL"
    assert source_quote in result["response"]
    assert invalid_quote not in result["response"]
    assert [citation["evidence_id"] for citation in result["citations"]] == ["e1"]
    assert result["claims"][0]["evidence_ids"] == ["e1"]
    assert client.closed is True
