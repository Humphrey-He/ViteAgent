import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.llm.embeddings import EmbeddingUnavailable, embed_texts
from app.models import KnowledgeChunk, KnowledgeDocument

MAX_CHILD_CHARS = 1000
CHUNK_OVERLAP_CHARS = 120
EmbeddingFunction = Callable[[list[str]], Awaitable[list[list[float]]]]


@dataclass(frozen=True)
class Section:
    path: str
    content: str


@dataclass(frozen=True)
class ChildChunk:
    parent_id: UUID
    section_path: str
    chunk_index: int
    content: str


def parse_frontmatter(markdown: str) -> tuple[dict[str, str], str]:
    if not markdown.startswith("---\n"):
        raise ValueError("knowledge Markdown must start with YAML-style metadata frontmatter")
    closing_index = markdown.find("\n---\n", 4)
    if closing_index < 0:
        raise ValueError("knowledge Markdown frontmatter is missing its closing delimiter")

    metadata: dict[str, str] = {}
    for line in markdown[4:closing_index].splitlines():
        key, separator, value = line.partition(":")
        if separator:
            metadata[key.strip()] = value.strip().strip('"').strip("'")
    body = markdown[closing_index + 5 :].strip()
    for required in ("title", "source_uri", "publisher", "version"):
        if not metadata.get(required):
            raise ValueError(f"knowledge Markdown metadata is missing {required}")
    if not body:
        raise ValueError("knowledge Markdown body is empty")
    return metadata, body


def split_sections(markdown: str, default_title: str) -> list[Section]:
    headings: list[str] = []
    sections: list[Section] = []
    body_lines: list[str] = []

    def flush() -> None:
        content = "\n".join(body_lines).strip()
        if content:
            sections.append(Section(" > ".join(headings) or default_title, content))
        body_lines.clear()

    for line in markdown.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if not heading:
            body_lines.append(line)
            continue
        flush()
        level = len(heading.group(1))
        headings[:] = headings[: level - 1]
        headings.append(heading.group(2))
    flush()
    return sections or [Section(default_title, markdown)]


def split_child_chunks(section: Section, parent_id: UUID, start_index: int) -> list[ChildChunk]:
    text = section.content
    chunks: list[str] = []
    while len(text) > MAX_CHILD_CHARS:
        split_at = text.rfind("\n", 0, MAX_CHILD_CHARS)
        if split_at < MAX_CHILD_CHARS // 2:
            split_at = MAX_CHILD_CHARS
        chunks.append(text[:split_at].strip())
        text = text[max(0, split_at - CHUNK_OVERLAP_CHARS) :].strip()
    if text:
        chunks.append(text)
    return [
        ChildChunk(parent_id, section.path, start_index + offset, content)
        for offset, content in enumerate(chunks)
    ]


async def _embedding_vectors(
    texts: list[str], embedding_function: EmbeddingFunction | None
) -> tuple[str | None, list[list[float]] | None]:
    if embedding_function is None:
        settings = get_settings()
        if not settings.embedding_model_name:
            return None, None
        embedding_function = embed_texts
    try:
        return get_settings().embedding_model_name, await embedding_function(texts)
    except EmbeddingUnavailable:
        return None, None


async def ingest_markdown(
    session: AsyncSession,
    markdown: str,
    *,
    embedding_function: EmbeddingFunction | None = None,
) -> dict[str, str | int | bool]:
    metadata, body = parse_frontmatter(markdown)
    content_hash = hashlib.sha256(
        json.dumps({"metadata": metadata, "body": body}, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        lock_key = int.from_bytes(
            hashlib.sha256(f"{metadata['source_uri']}|{metadata['version']}".encode()).digest()[:8],
            "big", signed=True,
        )
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
    document = await session.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.source_uri == metadata["source_uri"],
            KnowledgeDocument.version == metadata["version"],
        )
    )
    if document is not None and document.content_hash == content_hash and document.status == "PUBLISHED":
        existing_embedding = await session.scalar(
            select(KnowledgeChunk.id).where(
                KnowledgeChunk.document_id == document.id,
                KnowledgeChunk.parent_chunk_id.is_not(None),
                KnowledgeChunk.embedding.is_not(None),
                KnowledgeChunk.embedding_model == get_settings().embedding_model_name,
            ).limit(1)
        )
        if existing_embedding is not None or not get_settings().embedding_model_name:
            await session.commit()
            return {
                "document_id": str(document.id),
                "child_chunks": 0,
                "unchanged": True,
                "embedded": existing_embedding is not None,
            }

    sections = split_sections(body, metadata["title"])
    parent_rows = [
        KnowledgeChunk(
            id=uuid4(),
            document_id=document.id if document else UUID(int=0),
            chunk_index=section_index * 10000,
            section_path=section.path,
            content=section.content,
        )
        for section_index, section in enumerate(sections)
    ]
    child_chunks: list[ChildChunk] = []
    for section_index, section in enumerate(sections):
        child_chunks.extend(
            split_child_chunks(section, parent_rows[section_index].id, section_index * 10000 + 1)
        )
    model_name, vectors = await _embedding_vectors(
        [chunk.content for chunk in child_chunks], embedding_function
    )

    if document is None:
        document = KnowledgeDocument(
            title=metadata["title"],
            source_uri=metadata["source_uri"],
            publisher=metadata["publisher"],
            version=metadata["version"],
            content_hash=content_hash,
            status="PUBLISHED",
        )
        session.add(document)
        await session.flush()
    else:
        await session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id))
        document.title = metadata["title"]
        document.publisher = metadata["publisher"]
        document.content_hash = content_hash
        document.status = "PUBLISHED"
        await session.flush()

    for parent in parent_rows:
        parent.document_id = document.id
    session.add_all(parent_rows)
    await session.flush()

    child_rows = [
        KnowledgeChunk(
            document_id=document.id,
            parent_chunk_id=chunk.parent_id,
            chunk_index=chunk.chunk_index,
            section_path=chunk.section_path,
            content=chunk.content,
            embedding=vectors[offset] if vectors else None,
            embedding_model=model_name if vectors else None,
        )
        for offset, chunk in enumerate(child_chunks)
    ]
    session.add_all(child_rows)
    await session.commit()
    return {
        "document_id": str(document.id),
        "child_chunks": len(child_rows),
        "unchanged": False,
        "embedded": bool(vectors),
    }


async def ingest_file(path: Path) -> dict[str, str | int | bool]:
    from app.core.database import get_session_factory

    async with get_session_factory()() as session:
        return await ingest_markdown(session, path.read_text(encoding="utf-8"))


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Ingest one curated VitaAgent Markdown document.")
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    result = asyncio.run(ingest_file(args.path))
    print(result)


if __name__ == "__main__":
    main()
