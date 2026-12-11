from collections.abc import Iterator

import pytest

from app.core.config import get_settings


@pytest.fixture(autouse=True)
def use_mock_model_services(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("MODEL_PROVIDER", "mock")
    monkeypatch.setenv("MODEL_BASE_URL", "")
    monkeypatch.setenv("MODEL_API_KEY", "")
    monkeypatch.setenv("MODEL_NAME", "")
    monkeypatch.setenv("EMBEDDING_MODEL_NAME", "")
    monkeypatch.setenv("RERANKER_MODEL_NAME", "")
    monkeypatch.setenv("RERANKER_BASE_URL", "")
    monkeypatch.setenv("RERANKER_API_KEY", "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
