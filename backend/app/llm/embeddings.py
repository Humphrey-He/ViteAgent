import math
from collections.abc import Sequence

from openai import APIError, AsyncOpenAI

from app.core.config import get_settings


class EmbeddingUnavailable(RuntimeError):
    pass


async def embed_texts(texts: Sequence[str]) -> list[list[float]]:
    settings = get_settings()
    if not settings.embedding_model_name:
        raise EmbeddingUnavailable("EMBEDDING_MODEL_NAME is not configured")
    if settings.model_provider != "openai-compatible" or not settings.model_base_url or not settings.model_api_key:
        raise EmbeddingUnavailable("an OpenAI-compatible embedding provider is not configured")

    client = AsyncOpenAI(
        api_key=settings.model_api_key.get_secret_value(),
        base_url=settings.model_base_url,
        timeout=30,
        max_retries=0,
    )
    try:
        response = await client.embeddings.create(
            model=settings.embedding_model_name,
            input=list(texts),
        )
    except APIError as exc:
        raise EmbeddingUnavailable("embedding provider request failed") from exc
    finally:
        await client.close()

    vectors = [list(item.embedding) for item in sorted(response.data, key=lambda item: item.index)]
    if len(vectors) != len(texts):
        raise EmbeddingUnavailable("embedding provider returned an unexpected number of vectors")
    if any(len(vector) != 1536 or not all(math.isfinite(value) for value in vector) for vector in vectors):
        raise EmbeddingUnavailable("embedding provider must return finite 1536-dimensional vectors")
    return vectors
