import asyncio
import hashlib
import logging
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO

from fastembed import TextEmbedding
from pgvector.sqlalchemy import Vector
from pypdf import PdfReader
from sqlalchemy import select, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.config import redact_text, settings
from app.shared.models import PolicyChunk, PolicyDocument, new_id

logger = logging.getLogger("opsexception.policy")


class PolicyRAGError(ValueError):
    pass


@dataclass(frozen=True)
class PolicyIngestResult:
    """Metadata returned after a policy document and its chunks are written."""

    document: PolicyDocument
    extracted_chars: int
    section_count: int
    chunk_count: int
    embedding_model: str
    embedding_dimensions: int


@lru_cache(maxsize=1)
def _embedder() -> TextEmbedding:
    """Load one local CPU embedding model and reuse it across requests."""
    return TextEmbedding(model_name=settings.policy_embedding_model)


def _embed_sync(texts: list[str]) -> list[list[float]]:
    vectors = _embedder().embed(texts)
    return [vector.tolist() if hasattr(vector, "tolist") else list(vector) for vector in vectors]


def _validate_embedding_dimensions(vector: list[float]) -> None:
    expected = settings.policy_embedding_dimensions
    if len(vector) != expected:
        raise PolicyRAGError(
            f"Embedding dimension mismatch: expected {expected}, got {len(vector)}. "
            "Check POLICY_EMBEDDING_MODEL and POLICY_EMBEDDING_DIMENSIONS."
        )


async def _embed(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    try:
        vectors = await asyncio.to_thread(_embed_sync, texts)
    except Exception as exc:
        logger.error(
            "Local embedding generation failed for %d text(s): %s",
            len(texts),
            redact_text(str(exc)),
        )
        raise PolicyRAGError("The local embedding model could not create embeddings.") from exc
    for vector in vectors:
        _validate_embedding_dimensions(vector)
    return vectors


def _extract_text(filename: str, content: bytes) -> str:
    if filename.lower().endswith(".pdf"):
        try:
            reader = PdfReader(BytesIO(content))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as exc:
            raise PolicyRAGError("The uploaded PDF could not be read.") from exc
    else:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise PolicyRAGError("Policy text files must use UTF-8 encoding.") from exc
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 40:
        raise PolicyRAGError("The policy document contains too little extractable text.")
    return text


# Markdown headings and titled section headings; numbered list items (which
# usually end in a period) must not be mistaken for new policy sections.
_HEADING_PATTERN = re.compile(
    r"(?mi)(?=^(?:\s*#{1,6}\s+[^\n]+"
    r"|\d+(?:\.\d+)*[.)]?\s+[A-Za-z][^\n]{1,100}(?<!\.)\s*"
    r"|(?:section|article)\s+\d+[.:]?\s+[A-Za-z][^\n]{1,100}(?<!\.)\s*)$)"
)


def _chunk_text(text: str, max_chars: int = 1800, overlap: int = 200) -> list[tuple[str | None, str]]:
    sections = [part.strip() for part in re.split(_HEADING_PATTERN, text) if part.strip()]
    merged: list[str] = []
    pending_headings: list[str] = []
    for section in reversed(sections):
        # Heading-only fragments carry no retrievable content on their own;
        # attach them to the following section.
        if "\n" not in section and _HEADING_PATTERN.match(section):
            pending_headings.insert(0, section)
        else:
            merged.insert(0, "\n".join([*pending_headings, section]))
            pending_headings.clear()
    if pending_headings and merged:
        merged[0] = "\n".join([*pending_headings, merged[0]])
    elif pending_headings:
        merged = ["\n".join(pending_headings)]
    chunks: list[tuple[str | None, str]] = []
    for section in merged:
        lines = section.splitlines()
        first = lines[0].lstrip("#").strip()
        heading = (
            first[:255]
            if first and (len(lines) > 1 or _HEADING_PATTERN.match(section)) and len(first) < 255
            else None
        )
        while len(section) > max_chars:
            cut = section.rfind(" ", 0, max_chars)
            if cut < max_chars // 2:
                cut = max_chars
            chunks.append((heading, section[:cut].strip()))
            section = section[max(0, cut - overlap):].strip()
        if section:
            chunks.append((heading, section))
    return chunks


async def ingest_policy(
    session: AsyncSession, *, tenant_id: str, actor: str, filename: str,
    title: str, version: str, content: bytes,
) -> PolicyIngestResult:
    """Extract, chunk, embed and stage a tenant-scoped policy document.

    The caller owns the transaction and commits after adding any audit event so
    the document, chunks and audit trail are persisted atomically.
    """
    if len(content) > settings.max_upload_bytes:
        raise PolicyRAGError("Policy document exceeds the configured upload limit.")
    if not filename.lower().endswith((".pdf", ".txt", ".md")):
        raise PolicyRAGError("Only PDF, TXT and Markdown policy documents are supported.")
    digest = hashlib.sha256(content).hexdigest()
    existing = await session.scalar(select(PolicyDocument).where(
        PolicyDocument.tenant_id == tenant_id, PolicyDocument.sha256 == digest
    ))
    if existing:
        raise PolicyRAGError("This exact policy document has already been uploaded.")
    extracted = _extract_text(filename, content)
    pieces = _chunk_text(extracted)
    if not pieces:
        raise PolicyRAGError("No policy sections could be extracted.")
    embeddings = await _embed([piece for _, piece in pieces])
    doc = PolicyDocument(
        id=new_id("pdoc"), tenant_id=tenant_id, title=title.strip(),
        original_filename=filename[:255], sha256=digest, version=version.strip(),
        status="indexed", uploaded_by=actor,
    )
    session.add(doc)
    await session.flush()
    for index, ((section, body), vector) in enumerate(zip(pieces, embeddings, strict=True)):
        session.add(PolicyChunk(
            id=new_id("pch"), tenant_id=tenant_id, document_id=doc.id,
            chunk_index=index, section=section, content=body, embedding=vector,
        ))
    await session.flush()
    result = PolicyIngestResult(
        document=doc,
        extracted_chars=len(extracted),
        section_count=len(pieces),
        chunk_count=len(pieces),
        embedding_model=settings.policy_embedding_model,
        embedding_dimensions=settings.policy_embedding_dimensions,
    )
    logger.info(
        "Staged policy document %s for tenant %s: %d chars, %d chunk(s), %s/%d dims",
        doc.id,
        redact_text(tenant_id),
        result.extracted_chars,
        result.chunk_count,
        result.embedding_model,
        result.embedding_dimensions,
    )
    return result


async def search_policy(
    session: AsyncSession, *, tenant_id: str, query: str, limit: int = 5,
) -> list[dict]:
    query = query.strip()
    if not query:
        raise PolicyRAGError("A non-empty policy query is required.")
    vector = (await _embed([query]))[0]
    bounded_limit = max(1, min(limit, 10))
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        embedding = type_coerce(PolicyChunk.embedding, Vector(settings.policy_embedding_dimensions))
        distance = embedding.cosine_distance(vector)
        statement = (
            select(PolicyChunk, PolicyDocument, distance.label("distance"))
            .join(PolicyDocument, PolicyChunk.document_id == PolicyDocument.id)
            .where(
                PolicyChunk.tenant_id == tenant_id,
                PolicyDocument.tenant_id == tenant_id,
            )
            .order_by(distance)
            .limit(bounded_limit)
        )
        try:
            ranked = (await session.execute(statement)).all()
        except Exception as exc:
            logger.error(
                "PostgreSQL policy vector search failed for tenant %s: %s",
                redact_text(tenant_id),
                redact_text(str(exc)),
            )
            raise PolicyRAGError(
                "Policy vector search failed. Check stored embedding dimensions."
            ) from exc
        scored = [(1.0 - float(distance), row, doc) for row, doc, distance in ranked]
    else:
        rows = (await session.execute(
            select(PolicyChunk, PolicyDocument)
            .join(PolicyDocument, PolicyChunk.document_id == PolicyDocument.id)
            .where(
                PolicyChunk.tenant_id == tenant_id,
                PolicyDocument.tenant_id == tenant_id,
            )
        )).all()
        scored = []
        norm_query = math.sqrt(sum(x*x for x in vector)) or 1.0
        for row, doc in rows:
            if len(row.embedding) != len(vector):
                raise PolicyRAGError(
                    "Stored policy embedding dimensions do not match the query embedding dimensions."
                )
            norm_row = math.sqrt(sum(x*x for x in row.embedding)) or 1.0
            score = sum(a*b for a, b in zip(vector, row.embedding, strict=True)) / (norm_query * norm_row)
            scored.append((score, row, doc))
        scored.sort(key=lambda item: item[0], reverse=True)
    results = []
    for score, row, doc in scored[:bounded_limit]:
        results.append({
            "document_id": doc.id, "title": doc.title, "version": doc.version,
            "filename": doc.original_filename,
            "section": row.section, "chunk_id": row.id, "chunk_index": row.chunk_index,
            "content": row.content,
            "similarity": round(score, 4),
            "citation": f"{doc.title} v{doc.version}" + (
                f", {row.section}" if row.section else f", chunk {row.chunk_index + 1}"
            ),
        })
    logger.info(
        "Policy search for tenant %s returned %d result(s)",
        redact_text(tenant_id),
        len(results),
    )
    return results
