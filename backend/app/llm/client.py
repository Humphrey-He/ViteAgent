from openai import AsyncOpenAI

from app.core.config import get_settings


def create_model_client() -> AsyncOpenAI | None:
    settings = get_settings()
    if settings.model_provider == "mock":
        return None
    if settings.model_provider != "openai-compatible":
        raise ValueError(f"Unsupported model provider: {settings.model_provider}")
    if not settings.model_api_key or not settings.model_base_url:
        raise ValueError("MODEL_API_KEY and MODEL_BASE_URL are required for this provider")

    return AsyncOpenAI(
        api_key=settings.model_api_key.get_secret_value(),
        base_url=settings.model_base_url,
        timeout=30.0,
        max_retries=1,
    )
