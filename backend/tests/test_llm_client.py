from types import SimpleNamespace

from pydantic import SecretStr

import app.llm.client as llm_client


def test_model_client_leaves_retries_to_durable_run_queue(monkeypatch) -> None:
    captured: dict[str, object] = {}
    settings = SimpleNamespace(
        model_provider="openai-compatible",
        model_api_key=SecretStr("test-key"),
        model_base_url="https://provider.example/v1",
    )

    def create_client(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(llm_client, "get_settings", lambda: settings)
    monkeypatch.setattr(llm_client, "AsyncOpenAI", create_client)

    llm_client.create_model_client()

    assert captured["timeout"] == 30.0
    assert captured["max_retries"] == 0
