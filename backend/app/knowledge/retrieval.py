import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.llm.embeddings import EmbeddingUnavailable, embed_texts
from app.models import KnowledgeChunk, KnowledgeDocument

DENSE_TOP_K = 20
BM25_TOP_K = 20
RERANK_TOP_K = 5
RRF_K = 60
MIN_DENSE_SIMILARITY = 0.3
MAX_EVIDENCE_CHARS = 1200
TOKEN_PATTERN = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+", re.IGNORECASE)


@dataclass
class Candidate:
    chunk_id: UUID
    document_id: UUID
    parent_chunk_id: UUID | None
    title: str
    source_uri: str
    version: str
    section_path: str
    content: str
    lexical_score: float = 0.0
    dense_similarity: float | None = None
    fused_score: float = 0.0
    rerank_score: float | None = None


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for match in TOKEN_PATTERN.findall(text.lower()):
        if re.fullmatch(r"[\u3400-\u9fff]+", match):
            if len(match) == 1:
                tokens.append(match)
            else:
                tokens.extend(match[index : index + 2] for index in range(len(match) - 1))
        else:
            tokens.append(match)
    return tokens


def bm25_scores(query: str, documents: list[str]) -> list[float]:
    query_terms = Counter(tokenize(query))
    tokenized = [tokenize(document) for document in documents]
    if not query_terms or not tokenized:
        return [0.0] * len(documents)

    average_length = sum(map(len, tokenized)) / len(tokenized) or 1.0
    document_frequencies: Counter[str] = Counter()
    for tokens in tokenized:
        document_frequencies.update(set(tokens))

    scores: list[float] = []
    for tokens in tokenized:
        term_frequencies = Counter(tokens)
        document_length = len(tokens)
        score = 0.0
        for term, query_frequency in query_terms.items():
            frequency = term_frequencies[term]
            if frequency == 0:
                continue
            document_frequency = document_frequencies[term]
            inverse_frequency = math.log1p(
                (len(tokenized) - document_frequency + 0.5) / (document_frequency + 0.5)
            )
            denominator = frequency + 1.5 * (1 - 0.75 + 0.75 * document_length / average_length)
            score += query_frequency * inverse_frequency * frequency * 2.5 / denominator
        scores.append(score)
    return scores


def _build_candidate(row: Any) -> Candidate:
    chunk, document = row
    return Candidate(
        chunk_id=chunk.id,
        document_id=document.id,
        parent_chunk_id=chunk.parent_chunk_id,
        title=document.title,
        source_uri=document.source_uri,
        version=document.version,
        section_path=chunk.section_path,
        content=chunk.content,
    )


async def _lexical_candidates(session: AsyncSession, query: str) -> list[Candidate]:
    rows = list((await session.execute(
        select(KnowledgeChunk, KnowledgeDocument)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(
            KnowledgeDocument.status == "PUBLISHED",
            KnowledgeChunk.parent_chunk_id.is_not(None),
        )
    )).all())
    candidates = [_build_candidate(row) for row in rows]
    scores = bm25_scores(query, [candidate.content for candidate in candidates])
    for candidate, score in zip(candidates, scores, strict=True):
        candidate.lexical_score = score
    return sorted(
        (candidate for candidate in candidates if candidate.lexical_score > 0),
        key=lambda candidate: candidate.lexical_score,
        reverse=True,
    )[:BM25_TOP_K]


async def _dense_candidates(session: AsyncSession, query: str) -> list[Candidate]:
    query_vector = (await embed_texts([query]))[0]
    distance = KnowledgeChunk.embedding.cosine_distance(query_vector)
    rows = list((await session.execute(
        select(KnowledgeChunk, KnowledgeDocument, distance.label("distance"))
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(
            KnowledgeDocument.status == "PUBLISHED",
            KnowledgeChunk.parent_chunk_id.is_not(None),
            KnowledgeChunk.embedding.is_not(None),
            KnowledgeChunk.embedding_model == get_settings().embedding_model_name,
        )
        .order_by(distance)
        .limit(DENSE_TOP_K)
    )).all())
    candidates: list[Candidate] = []
    for chunk, document, cosine_distance in rows:
        similarity = 1 - float(cosine_distance)
        if similarity < MIN_DENSE_SIMILARITY:
            continue
        candidate = _build_candidate((chunk, document))
        candidate.dense_similarity = similarity
        candidates.append(candidate)
    return candidates


async def _rerank(query: str, candidates: list[Candidate]) -> tuple[list[Candidate], str | None]:
    if not candidates:
        return [], None
    settings = get_settings()
    if not settings.reranker_model_name or not settings.reranker_base_url:
        return candidates, "RERANKER_NOT_CONFIGURED"
    try:
        api_key = settings.reranker_api_key or settings.model_api_key
        headers = {"Authorization": f"Bearer {api_key.get_secret_value()}"} if api_key else {}
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{settings.reranker_base_url.rstrip('/')}/rerank",
                headers=headers,
                json={"model": settings.reranker_model_name, "query": query,
                      "documents": [candidate.content for candidate in candidates],
                      "top_n": len(candidates)},
            )
            response.raise_for_status()
            results = response.json()["results"]
        scores = {int(item["index"]): float(item["relevance_score"]) for item in results}
        if set(scores) != set(range(len(candidates))) or not all(math.isfinite(score) for score in scores.values()):
            raise ValueError("invalid reranker result indices or scores")
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return candidates, "RERANKER_UNAVAILABLE"
    for index, candidate in enumerate(candidates):
        candidate.rerank_score = scores[index]
    return sorted(candidates, key=lambda candidate: candidate.rerank_score or 0.0, reverse=True), None


def _fuse_rankings(
    lexical: list[Candidate], dense: list[Candidate]
) -> list[Candidate]:
    merged: dict[UUID, Candidate] = {}
    for ranked in (lexical, dense):
        for rank, candidate in enumerate(ranked, start=1):
            current = merged.get(candidate.chunk_id)
            if current is None:
                current = Candidate(
                    chunk_id=candidate.chunk_id,
                    document_id=candidate.document_id,
                    parent_chunk_id=candidate.parent_chunk_id,
                    title=candidate.title,
                    source_uri=candidate.source_uri,
                    version=candidate.version,
                    section_path=candidate.section_path,
                    content=candidate.content,
                )
                merged[candidate.chunk_id] = current
            current.fused_score += 1 / (RRF_K + rank)
            current.lexical_score = max(current.lexical_score, candidate.lexical_score)
            if candidate.dense_similarity is not None:
                current.dense_similarity = candidate.dense_similarity
    return sorted(merged.values(), key=lambda candidate: candidate.fused_score, reverse=True)


async def hybrid_search(session: AsyncSession, query: str) -> dict[str, Any]:
    lexical = await _lexical_candidates(session, query)
    dense: list[Candidate] = []
    warnings: list[str] = []
    settings = get_settings()
    if settings.embedding_model_name and session.bind is not None and session.bind.dialect.name == "postgresql":
        try:
            async with session.begin_nested():
                dense = await _dense_candidates(session, query)
        except (EmbeddingUnavailable, SQLAlchemyError):
            warnings.append("dense retrieval is unavailable; results use keyword retrieval")
    elif not settings.embedding_model_name:
        warnings.append("embedding model is not configured; results use keyword retrieval")

    fused = _fuse_rankings(lexical, dense)
    deduplicated: list[Candidate] = []
    seen_sections: set[tuple[UUID, UUID | None]] = set()
    for candidate in fused:
        section_key = (candidate.document_id, candidate.parent_chunk_id)
        if section_key in seen_sections:
            continue
        deduplicated.append(candidate)
        seen_sections.add(section_key)
        if len(deduplicated) >= DENSE_TOP_K:
            break

    reranked, rerank_warning = await _rerank(query, deduplicated)
    if rerank_warning:
        warnings.append(rerank_warning)
    selected = reranked[:RERANK_TOP_K]
    evidence = [
        {
            "evidence_id": str(candidate.chunk_id),
            "document_id": str(candidate.document_id),
            "document_title": candidate.title,
            "chunk_id": str(candidate.chunk_id),
            "content": candidate.content[:MAX_EVIDENCE_CHARS],
            "source_uri": candidate.source_uri,
            "version": candidate.version,
            "section_path": candidate.section_path,
            "retrieval_score": candidate.fused_score,
            "rerank_score": candidate.rerank_score,
        }
        for candidate in selected
    ]
    # Retrieval establishes available evidence, while claim coverage is assessed
    # by the answer composer. A lexical match alone cannot establish support.
    evidence_status = "PARTIAL" if evidence else "INSUFFICIENT"
    citations = [
        {
            "evidence_id": item["evidence_id"],
            "title": item["document_title"],
            "source_uri": item["source_uri"],
            "version": item["version"],
        }
        for item in evidence
    ]
    return {
        "rewritten_query": query,
        "evidence_status": evidence_status,
        "evidence": evidence,
        "citations": citations,
        "warnings": warnings,
        "retrieval_mode": "hybrid" if dense else "keyword",
    }
