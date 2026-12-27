import asyncio
import hashlib
import logging
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, type_coerce

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

from app.policy.chunking import chunk_policy_document
from app.policy.extraction import PolicyExtractionError, extract_policy_document
from app.retrieval.bm25 import build_lexical_index, lexical_search
from app.retrieval.fusion import rrf_fuse_rankings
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
def _embedder() -> Any:
    """Load one local CPU embedding model and reuse it across requests."""
    from fastembed import TextEmbedding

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
    """Compatibility wrapper returning normalized extracted text.

    New ingestion uses extract_policy_document() for page/metadata-aware
    extraction; this wrapper remains for existing callers/tests.
    """
    try:
        return extract_policy_document(filename, content).text
    except PolicyExtractionError as exc:
        # Preserve historical message for invalid/unencrypted PDF reads.
        if filename.lower().endswith(".pdf") and "could not be read" in str(exc).lower():
            raise PolicyRAGError("The uploaded PDF could not be read.") from exc
        raise PolicyRAGError(str(exc)) from exc


# Compatibility chunking wrapper. Prefer chunk_policy_document() for
# page/section-aware chunks; this keeps existing call sites/tests stable.
def _chunk_text(text: str, max_chars: int = 1800, overlap: int = 200) -> list[tuple[str | None, str]]:
    from app.policy.extraction import ExtractedPage, ExtractionResult

    result = ExtractionResult(
        filename="policy.txt",
        file_type="txt",
        pages=[ExtractedPage(page_number=None, text=text, extraction_method="txt")],
        text=text,
        metadata={},
    )
    chunks = chunk_policy_document(result, max_chars=max_chars, overlap_chars=overlap)
    return [(chunk.section, chunk.content) for chunk in chunks]


async def ingest_policy(
    session: "AsyncSession", *, tenant_id: str, actor: str, filename: str,
    title: str, version: str, content: bytes,
) -> PolicyIngestResult:
    """Extract, chunk, embed and stage a tenant-scoped policy document.

    The caller owns the transaction and commits after adding any audit event so
    the document, chunks and audit trail are persisted atomically.
    """
    if len(content) > settings.max_upload_bytes:
        raise PolicyRAGError("Policy document exceeds the configured upload limit.")
    allowed = (".pdf", ".txt", ".md", ".markdown", ".docx")
    if not filename.lower().endswith(allowed):
        # Keep legacy message substring for existing clients/tests.
        raise PolicyRAGError("Only PDF, TXT and Markdown policy documents are supported (DOCX also supported).")
    digest = hashlib.sha256(content).hexdigest()
    existing = await session.scalar(select(PolicyDocument).where(
        PolicyDocument.tenant_id == tenant_id, PolicyDocument.sha256 == digest
    ))
    if existing:
        raise PolicyRAGError("This exact policy document has already been uploaded.")

    try:
        extracted = extract_policy_document(filename, content)
    except PolicyExtractionError as exc:
        # Preserve historical PDF read error message.
        if filename.lower().endswith(".pdf") and "could not be read" in str(exc).lower():
            raise PolicyRAGError("The uploaded PDF could not be read.") from exc
        raise PolicyRAGError(str(exc)) from exc

    chunks = chunk_policy_document(extracted, max_chars=1800, overlap_chars=200)
    if not chunks:
        raise PolicyRAGError("No policy sections could be extracted.")

    embeddings = await _embed([chunk.content for chunk in chunks])
    doc = PolicyDocument(
        id=new_id("pdoc"), tenant_id=tenant_id, title=title.strip(),
        original_filename=filename[:255], sha256=digest, version=version.strip(),
        status="indexed", uploaded_by=actor,
    )
    session.add(doc)
    await session.flush()
    for chunk, vector in zip(chunks, embeddings, strict=True):
        session.add(PolicyChunk(
            id=new_id("pch"), tenant_id=tenant_id, document_id=doc.id,
            chunk_index=chunk.chunk_index, section=chunk.section, content=chunk.content, embedding=vector,
        ))
    await session.flush()
    result = PolicyIngestResult(
        document=doc,
        extracted_chars=len(extracted.text),
        # Preserve existing API meaning: count of chunk/section units.
        section_count=len(chunks),
        chunk_count=len(chunks),
        embedding_model=settings.policy_embedding_model,
        embedding_dimensions=settings.policy_embedding_dimensions,
    )
    logger.info(
        "Staged policy document %s for tenant %s: %d chars, %d chunk(s), %s/%d dims, file_type=%s, methods=%s",
        doc.id,
        redact_text(tenant_id),
        result.extracted_chars,
        result.chunk_count,
        result.embedding_model,
        result.embedding_dimensions,
        extracted.file_type,
        ",".join(extracted.metadata.get("extraction_methods", [extracted.file_type])),
    )
    return result


def _citation(*, title: str, version: str, section: str | None, chunk_index: int) -> str:
    return f"{title} v{version}" + (
        f", {section}" if section else f", chunk {chunk_index + 1}"
    )


def _candidate_document(
    *,
    chunk_id: str,
    document_id: str,
    title: str,
    version: str,
    filename: str,
    section: str | None,
    chunk_index: int,
    content: str,
) -> dict:
    return {
        "chunk_id": chunk_id,
        "document_id": document_id,
        "title": title,
        "version": version,
        "filename": filename,
        "section": section,
        "chunk_index": chunk_index,
        "content": content,
        "citation": _citation(
            title=title, version=version, section=section, chunk_index=chunk_index
        ),
    }


def _policy_candidate(*, row: PolicyChunk, doc: PolicyDocument) -> dict:
    return _candidate_document(
        chunk_id=row.id,
        document_id=doc.id,
        title=doc.title,
        version=doc.version,
        filename=doc.original_filename,
        section=row.section,
        chunk_index=row.chunk_index,
        content=row.content,
    )


def _candidate_from_row(row: PolicyChunk, doc: PolicyDocument) -> dict:
    return {"row": row, "doc": doc, **_policy_candidate(row=row, doc=doc)}


def _candidate_from_projection(row: Any) -> dict:
    # Row is a SQLAlchemy Row mapping selected without embedding columns.
    return _candidate_document(
        chunk_id=row.chunk_id,
        document_id=row.document_id,
        title=row.title,
        version=row.version,
        filename=row.filename,
        section=row.section,
        chunk_index=row.chunk_index,
        content=row.content,
    )


def _semantic_candidates_postgres(
    rows: list[tuple[PolicyChunk, PolicyDocument, float]],
) -> list[dict[str, object]]:
    ranked: list[dict[str, object]] = []
    for row, doc, distance in rows:
        ranked.append(
            {
                "document": _candidate_from_row(row, doc),
                "score": 1.0 - float(distance),
            }
        )
    return ranked


def _semantic_candidates_python(
    rows: list[tuple[PolicyChunk, PolicyDocument]],
    query_vector: list[float],
) -> list[dict[str, object]]:
    scored: list[tuple[float, PolicyChunk, PolicyDocument]] = []
    norm_query = math.sqrt(sum(x * x for x in query_vector)) or 1.0
    for row, doc in rows:
        if len(row.embedding) != len(query_vector):
            raise PolicyRAGError(
                "Stored policy embedding dimensions do not match the query embedding dimensions."
            )
        norm_row = math.sqrt(sum(x * x for x in row.embedding)) or 1.0
        score = sum(a * b for a, b in zip(query_vector, row.embedding, strict=True)) / (
            norm_query * norm_row
        )
        scored.append((score, row, doc))
    scored.sort(key=lambda item: (-item[0], item[1].id))
    return [
        {"document": _candidate_from_row(row, doc), "score": float(score)}
        for score, row, doc in scored
    ]


def _lexical_candidates(
    rows: list[Any],
    *,
    query: str,
    limit: int,
) -> list[dict[str, object]]:
    documents = [_candidate_from_projection(row) for row in rows]
    index = build_lexical_index(documents, text_field="content")
    return lexical_search(query, index, top_k=limit)


def _fused_policy_results(
    *,
    semantic: list[dict[str, object]],
    lexical: list[dict[str, object]],
    limit: int,
) -> list[dict]:
    fused = rrf_fuse_rankings(
        {"semantic": semantic, "lexical": lexical},
        rrf_k=60,
        id_field="chunk_id",
    )
    results: list[dict] = []
    for row in fused[:limit]:
        document = row["document"]
        semantic_score = row["source_scores"].get("semantic")
        lexical_score = row["source_scores"].get("lexical")
        sources = [name for name in ("semantic", "lexical") if name in row["source_scores"]]
        results.append(
            {
                "document_id": document["document_id"],
                "title": document["title"],
                "version": document["version"],
                "filename": document["filename"],
                "section": document["section"],
                "chunk_id": document["chunk_id"],
                "chunk_index": document["chunk_index"],
                "content": document["content"],
                # Preserve existing similarity field as semantic similarity.
                # Lexical-only matches have no semantic score; keep 0.0 for
                # backward compatibility and expose retrieval_sources explicitly.
                "similarity": round(float(semantic_score), 4) if semantic_score is not None else 0.0,
                "semantic_score": round(float(semantic_score), 4) if semantic_score is not None else None,
                "lexical_score": round(float(lexical_score), 4) if lexical_score is not None else None,
                "rrf_score": round(float(row["rrf_score"]), 6),
                "retrieval_sources": sources,
                "match_source": "+".join(sources) if sources else "none",
                "citation": document["citation"],
            }
        )
    return results


# Bounded lexical candidate pool. Keeps latency/memory predictable and avoids
# scanning the whole tenant corpus. Independent from semantic LIMIT.
_MAX_LEXICAL_CANDIDATES = 30
_MAX_LEXICAL_SCAN_NON_POSTGRES = 200


def _lexical_candidate_limit(limit: int) -> int:
    return min(max(limit * 3, limit), _MAX_LEXICAL_CANDIDATES)


def _lexical_projection_statement(*, tenant_id: str):
    # Projection excludes PolicyChunk.embedding (pgvector) for lexical-only work.
    return (
        select(
            PolicyChunk.id.label("chunk_id"),
            PolicyChunk.document_id.label("document_id"),
            PolicyChunk.chunk_index.label("chunk_index"),
            PolicyChunk.section.label("section"),
            PolicyChunk.content.label("content"),
            PolicyDocument.title.label("title"),
            PolicyDocument.version.label("version"),
            PolicyDocument.original_filename.label("filename"),
        )
        .join(PolicyDocument, PolicyChunk.document_id == PolicyDocument.id)
        .where(
            PolicyChunk.tenant_id == tenant_id,
            PolicyDocument.tenant_id == tenant_id,
        )
    )


async def search_policy(
    session: "AsyncSession", *, tenant_id: str, query: str, limit: int = 5,
) -> list[dict]:
    """Search tenant policy chunks using hybrid semantic + lexical retrieval.

    Semantic retrieval uses local BGE embeddings + pgvector cosine distance on
    PostgreSQL (or deterministic Python cosine fallback on non-Postgres).
    Lexical retrieval is bounded and tenant-filtered:
    - PostgreSQL: Postgres full-text search (plainto_tsquery + ts_rank_cd)
      selects top-K candidate rows without loading embedding vectors.
    - Non-Postgres fallback: Python BM25 over a bounded, tenant-filtered
      projection (no embedding column) for local/test environments.

    Candidate sets are fused with rank-only RRF. The returned ``similarity``
    field remains semantic similarity for backward compatibility; callers should
    use ``retrieval_sources``/``semantic_score``/``lexical_score`` to interpret
    lexical-only matches.
    """
    query = query.strip()
    if not query:
        raise PolicyRAGError("A non-empty policy query is required.")
    vector = (await _embed([query]))[0]
    bounded_limit = max(1, min(limit, 10))
    lexical_limit = _lexical_candidate_limit(bounded_limit)

    # Semantic candidates (tenant-filtered).
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        from pgvector.sqlalchemy import Vector

        embedding = type_coerce(PolicyChunk.embedding, Vector(settings.policy_embedding_dimensions))
        distance = embedding.cosine_distance(vector)
        semantic_statement = (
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
            semantic_rows = (await session.execute(semantic_statement)).all()
        except Exception as exc:
            logger.error(
                "PostgreSQL policy vector search failed for tenant %s: %s",
                redact_text(tenant_id),
                redact_text(str(exc)),
            )
            raise PolicyRAGError(
                "Policy vector search failed. Check stored embedding dimensions."
            ) from exc
        semantic = _semantic_candidates_postgres(semantic_rows)

        # Lexical candidates (tenant-filtered, independent bounded SQL path).
        # Uses PostgreSQL FTS for bounded top-K candidate selection; does not
        # load pgvector embedding columns.
        ts_query = func.plainto_tsquery("english", query)
        ts_vector = func.to_tsvector("english", PolicyChunk.content)
        lexical_statement = (
            _lexical_projection_statement(tenant_id=tenant_id)
            .where(ts_vector.op("@@")(ts_query))
            .order_by(func.ts_rank_cd(ts_vector, ts_query).desc(), PolicyChunk.id.asc())
            .limit(lexical_limit)
        )
        lexical_rows = (await session.execute(lexical_statement)).all()
        lexical = [
            {"document": _candidate_from_projection(row), "score": float(row.lexical_score) if hasattr(row, "lexical_score") else 0.0}
            for row in lexical_rows
        ]
        # ts_rank_cd score is not selected as a named field above in the row mapping
        # except via ordering; recompute deterministic lexical rank score by position
        # is unnecessary because lexical rows are already ranked. Use BM25 over the
        # bounded FTS candidates for stable within-candidate scoring.
        lexical = _lexical_candidates(lexical_rows, query=query, limit=lexical_limit)
    else:
        semantic_rows = (await session.execute(
            select(PolicyChunk, PolicyDocument)
            .join(PolicyDocument, PolicyChunk.document_id == PolicyDocument.id)
            .where(
                PolicyChunk.tenant_id == tenant_id,
                PolicyDocument.tenant_id == tenant_id,
            )
        )).all()
        semantic = _semantic_candidates_python(semantic_rows, vector)[:bounded_limit]

        # Lexical candidates (tenant-filtered, independent bounded projection).
        # Non-Postgres fallback cannot use SQL FTS; use a bounded scan over
        # recent tenant chunks (no embedding column) then rank with BM25.
        lexical_scan_limit = max(lexical_limit, _MAX_LEXICAL_SCAN_NON_POSTGRES)
        lexical_rows = (await session.execute(
            _lexical_projection_statement(tenant_id=tenant_id)
            .order_by(PolicyChunk.created_at.desc(), PolicyChunk.id.asc())
            .limit(lexical_scan_limit)
        )).all()
        lexical = _lexical_candidates(lexical_rows, query=query, limit=lexical_limit)

    results = _fused_policy_results(semantic=semantic, lexical=lexical, limit=bounded_limit)
    logger.info(
        "Policy search for tenant %s returned %d result(s) (semantic=%d lexical=%d lexical_limit=%d)",
        redact_text(tenant_id),
        len(results),
        len(semantic),
        len(lexical),
        lexical_limit,
    )
    return results
