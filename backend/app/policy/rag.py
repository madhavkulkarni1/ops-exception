import asyncio
import hashlib
import json
import logging
import math
import urllib.error
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select, type_coerce
from sqlalchemy.exc import IntegrityError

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


@dataclass(frozen=True)
class PolicyEvidenceContext:
    """Controlled retrieval output for LangGraph policy evidence nodes."""

    tenant_id: str
    query: str
    evidence: list[dict]
    insufficient_evidence: bool
    status: str
    citations: list[str]


def _validate_tenant_id(tenant_id: str, *, operation: str) -> str:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise PolicyRAGError(f"A tenant_id is required for policy {operation}.")
    return tenant_id.strip()


@lru_cache(maxsize=1)
def _embedder() -> Any:
    """Load one local CPU embedding model and reuse it across requests."""
    from fastembed import TextEmbedding

    return TextEmbedding(model_name=settings.policy_embedding_model)


def _embed_sync(texts: list[str]) -> list[list[float]]:
    """Create vectors with the configured provider for both ingestion and search."""
    provider = settings.policy_embedding_provider.strip().lower()
    if provider == "fastembed":
        vectors = _embedder().embed(texts)
        return [vector.tolist() if hasattr(vector, "tolist") else list(vector) for vector in vectors]
    if provider != "ollama":
        raise PolicyRAGError(f"Unsupported policy embedding provider: {provider}")

    base_url = (settings.policy_embedding_base_url or "").strip().rstrip("/")
    if not base_url:
        raise PolicyRAGError("POLICY_EMBEDDING_BASE_URL is required for the Ollama provider.")
    payload = json.dumps({"model": settings.policy_embedding_model, "input": texts}).encode()
    headers = {"Content-Type": "application/json"}
    if settings.policy_embedding_api_key:
        headers["Authorization"] = f"Bearer {settings.policy_embedding_api_key.get_secret_value()}"
    request = urllib.request.Request(
        f"{base_url}/api/embed", data=payload, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.policy_embedding_timeout_seconds) as response:
            result = json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise PolicyRAGError("Ollama embedding service is unavailable or returned invalid JSON.") from exc
    vectors = result.get("embeddings") if isinstance(result, dict) else None
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        raise PolicyRAGError("Ollama returned an incomplete embedding batch.")
    normalized: list[list[float]] = []
    for vector in vectors:
        if not isinstance(vector, list) or not vector:
            raise PolicyRAGError("Ollama returned an invalid embedding vector.")
        normalized.append([float(value) for value in vector])
    return normalized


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
    if len(vectors) != len(texts):
        raise PolicyRAGError(
            "The local embedding model returned an incomplete embedding batch."
        )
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


_CHUNK_METADATA_PREFIX = "chunkmeta:"


def _normalize_page_numbers(values: Any) -> list[int]:
    if not isinstance(values, (list, tuple)):
        return []
    pages: set[int] = set()
    for value in values:
        if isinstance(value, bool) or value is None:
            continue
        try:
            page = int(value)
        except (TypeError, ValueError):
            continue
        if page > 0:
            pages.add(page)
    return sorted(pages)


def _encode_chunk_metadata(
    section: str | None,
    page_numbers: list[int] | None = None,
) -> str | None:
    """Store section and page metadata as distinct values in existing storage.

    The schema has no dedicated page/metadata column. JSON in the existing
    section text field keeps section and page values separate and decodable
    without a migration. Rows without page metadata keep a plain section.
    """
    pages = _normalize_page_numbers(page_numbers)
    if not pages:
        return section
    section_text = (section or "").strip() or None
    template = {
        "section": "",
        "page_start": pages[0],
        "page_end": pages[-1],
        "page_numbers": pages,
    }
    while True:
        payload = {**template, "section": section_text}
        encoded = _CHUNK_METADATA_PREFIX + json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        )
        if len(encoded) <= 255 or not section_text:
            return encoded[:255]
        overflow = len(encoded) - 255
        section_text = section_text[:-max(1, overflow)].rstrip() or None


def _decode_chunk_metadata(stored_section: str | None) -> tuple[str | None, list[int]]:
    if not stored_section:
        return None, []
    text = stored_section.strip()
    if not text.startswith(_CHUNK_METADATA_PREFIX):
        return stored_section, []
    try:
        payload = json.loads(text[len(_CHUNK_METADATA_PREFIX):])
    except (TypeError, ValueError):
        return stored_section, []
    if not isinstance(payload, dict):
        return stored_section, []
    raw_section = payload.get("section")
    section = raw_section.strip() if isinstance(raw_section, str) and raw_section.strip() else None
    pages = _normalize_page_numbers(payload.get("page_numbers"))
    if not pages:
        start_values = _normalize_page_numbers([payload.get("page_start")])
        end_values = _normalize_page_numbers([payload.get("page_end")])
        if start_values:
            start = start_values[0]
            end = end_values[0] if end_values and end_values[0] >= start else start
            pages = list(range(start, end + 1))
    return section, pages


async def _stored_chunk_count(
    session: "AsyncSession", *, tenant_id: str, document_id: str,
) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(PolicyChunk)
        .where(
            PolicyChunk.tenant_id == tenant_id,
            PolicyChunk.document_id == document_id,
        )
    )
    return int(count or 0)


async def _persist_policy_chunks(
    session: "AsyncSession",
    *,
    document: PolicyDocument,
    tenant_id: str,
    chunks: list[Any],
    embeddings: list[list[float]],
) -> int:
    """Replace a document's chunks inside the caller's transaction."""
    await session.execute(
        delete(PolicyChunk).where(
            PolicyChunk.tenant_id == tenant_id,
            PolicyChunk.document_id == document.id,
        )
    )
    for chunk, vector in zip(chunks, embeddings, strict=True):
        session.add(PolicyChunk(
            id=new_id("pch"),
            tenant_id=tenant_id,
            document_id=document.id,
            chunk_index=chunk.chunk_index,
            section=_encode_chunk_metadata(chunk.section, chunk.page_numbers),
            content=chunk.content,
            embedding=vector,
        ))
    await session.flush()
    stored = await _stored_chunk_count(session, tenant_id=tenant_id, document_id=document.id)
    if stored != len(chunks):
        raise PolicyRAGError(
            "Policy indexing is incomplete; the document was not marked as indexed."
        )
    return stored


async def ingest_policy(
    session: "AsyncSession", *, tenant_id: str, actor: str, filename: str,
    title: str, version: str, content: bytes,
    reindex_document_id: str | None = None,
) -> PolicyIngestResult:
    """Extract, chunk, embed and stage a tenant-scoped policy document.

    Exact duplicates are rejected. Re-ingesting changed content for the same
    tenant, filename and title replaces the document's chunks atomically. An
    incomplete previous ingestion is repaired by the same path.

    The caller owns the transaction and commits after adding any audit event so
    the document, chunks and audit trail are persisted atomically.
    """
    tenant_id = _validate_tenant_id(tenant_id, operation="ingestion")
    if len(content) > settings.max_upload_bytes:
        raise PolicyRAGError("Policy document exceeds the configured upload limit.")
    allowed = (".pdf", ".txt", ".md", ".markdown", ".docx")
    if not filename.lower().endswith(allowed):
        # Keep legacy message substring for existing clients/tests.
        raise PolicyRAGError("Only PDF, TXT and Markdown policy documents are supported (DOCX also supported).")
    digest = hashlib.sha256(content).hexdigest()
    normalized_filename = filename[:255]
    normalized_title = title.strip()
    normalized_version = version.strip()

    existing_by_hash = await session.scalar(select(PolicyDocument).where(
        PolicyDocument.tenant_id == tenant_id, PolicyDocument.sha256 == digest
    ))
    reingest_doc: PolicyDocument | None = None
    if existing_by_hash is not None:
        existing_chunks = await _stored_chunk_count(
            session, tenant_id=tenant_id, document_id=existing_by_hash.id
        )
        if (
            existing_by_hash.status == "indexed"
            and existing_chunks > 0
            and reindex_document_id != existing_by_hash.id
        ):
            raise PolicyRAGError("This exact policy document has already been uploaded.")
        # Recover an incomplete document or explicitly requested re-index.
        reingest_doc = existing_by_hash
    else:
        # Changed content for the same tenant document replaces it in place.
        reingest_doc = await session.scalar(
            select(PolicyDocument)
            .where(
                PolicyDocument.tenant_id == tenant_id,
                PolicyDocument.original_filename == normalized_filename,
                PolicyDocument.title == normalized_title,
            )
            .order_by(PolicyDocument.created_at.desc(), PolicyDocument.id.asc())
        )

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

    # Generate every embedding before touching stored records so embedding
    # failures leave existing documents and chunks unchanged.
    embeddings = await _embed([chunk.content for chunk in chunks])
    if len(embeddings) != len(chunks):
        raise PolicyRAGError("Policy embedding generation is incomplete.")

    try:
        async with session.begin_nested():
            if reingest_doc is not None:
                doc = reingest_doc
                doc.title = normalized_title
                doc.original_filename = normalized_filename
                doc.sha256 = digest
                doc.version = normalized_version
                doc.uploaded_by = actor
                doc.status = "processing"
                await session.flush()
            else:
                doc = PolicyDocument(
                    id=new_id("pdoc"), tenant_id=tenant_id, title=normalized_title,
                    original_filename=normalized_filename, sha256=digest,
                    version=normalized_version, status="processing", uploaded_by=actor,
                )
                session.add(doc)
                await session.flush()

            stored_count = await _persist_policy_chunks(
                session,
                document=doc,
                tenant_id=tenant_id,
                chunks=chunks,
                embeddings=embeddings,
            )
            if stored_count != len(chunks):
                raise PolicyRAGError(
                    "Policy indexing is incomplete; the document was not marked as indexed."
                )
            # Publish the document only after every chunk is persisted.
            doc.status = "indexed"
            await session.flush()
    except PolicyRAGError:
        raise
    except IntegrityError as exc:
        raise PolicyRAGError("This exact policy document has already been uploaded.") from exc
    except Exception as exc:
        logger.error(
            "Policy ingestion failed while indexing document for tenant %s: %s",
            redact_text(tenant_id),
            redact_text(str(exc)),
        )
        raise PolicyRAGError(
            "Policy indexing failed; the document was not marked as indexed."
        ) from exc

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


def _citation(
    *,
    title: str,
    version: str,
    section: str | None,
    chunk_index: int,
    page_numbers: list[int] | None = None,
) -> str:
    citation = f"{title} v{version}" + (
        f", {section}" if section else f", chunk {chunk_index + 1}"
    )
    pages = _normalize_page_numbers(page_numbers)
    if pages:
        label = "page" if len(pages) == 1 else "pages"
        citation += f", {label} {', '.join(str(page) for page in pages)}"
    return citation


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
    tenant_id: str | None = None,
    page_numbers: list[int] | None = None,
) -> dict:
    pages = _normalize_page_numbers(page_numbers)
    return {
        "tenant_id": tenant_id,
        "chunk_id": chunk_id,
        "document_id": document_id,
        "title": title,
        "version": version,
        "filename": filename,
        "section": section,
        "page_start": pages[0] if pages else None,
        "page_end": pages[-1] if pages else None,
        "page_numbers": pages,
        "chunk_index": chunk_index,
        "content": content,
        "citation": _citation(
            title=title,
            version=version,
            section=section,
            chunk_index=chunk_index,
            page_numbers=pages,
        ),
    }


def _policy_candidate(*, row: PolicyChunk, doc: PolicyDocument) -> dict:
    section, pages = _decode_chunk_metadata(row.section)
    row_tenant = getattr(row, "tenant_id", None)
    doc_tenant = getattr(doc, "tenant_id", None)
    return _candidate_document(
        tenant_id=row_tenant if row_tenant == doc_tenant else None,
        chunk_id=row.id,
        document_id=doc.id,
        title=doc.title,
        version=doc.version,
        filename=doc.original_filename,
        section=section,
        page_numbers=pages,
        chunk_index=row.chunk_index,
        content=row.content,
    )


def _candidate_from_row(row: PolicyChunk, doc: PolicyDocument) -> dict:
    return {"row": row, "doc": doc, **_policy_candidate(row=row, doc=doc)}


def _candidate_from_projection(row: Any) -> dict:
    # Row is a SQLAlchemy Row mapping selected without embedding columns.
    section, pages = _decode_chunk_metadata(row.section)
    return _candidate_document(
        tenant_id=getattr(row, "tenant_id", None),
        chunk_id=row.chunk_id,
        document_id=row.document_id,
        title=row.title,
        version=row.version,
        filename=row.filename,
        section=section,
        page_numbers=pages,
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


def _valid_citation_metadata(document: dict) -> bool:
    required_text = ("chunk_id", "document_id", "title", "version", "filename", "content")
    if any(
        not isinstance(document.get(field), str) or not document[field].strip()
        for field in required_text
    ):
        return False
    chunk_index = document.get("chunk_index")
    if isinstance(chunk_index, bool) or not isinstance(chunk_index, int) or chunk_index < 0:
        return False
    section = document.get("section")
    if section is not None and not isinstance(section, str):
        return False
    pages = document.get("page_numbers")
    if pages is not None:
        if not isinstance(pages, list):
            return False
        if any(
            isinstance(page, bool) or not isinstance(page, int) or page < 1
            for page in pages
        ):
            return False
    return True


def _sanitize_ranking(
    items: list[dict[str, object]],
    *,
    tenant_id: str | None,
) -> list[dict[str, object]]:
    """Drop invalid, duplicate or cross-tenant candidates from one source."""
    cleaned: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        document = item.get("document")
        if not isinstance(document, dict) or not _valid_citation_metadata(document):
            logger.warning("Dropping policy candidate with incomplete citation metadata.")
            continue
        if tenant_id is not None and document.get("tenant_id") != tenant_id:
            logger.warning("Dropping policy candidate outside the requested tenant.")
            continue
        chunk_id = document["chunk_id"]
        if chunk_id in seen:
            continue
        seen.add(chunk_id)
        safe_document = dict(document)
        pages = _normalize_page_numbers(safe_document.get("page_numbers"))
        safe_document["page_numbers"] = pages
        safe_document["page_start"] = pages[0] if pages else None
        safe_document["page_end"] = pages[-1] if pages else None
        safe_document["citation"] = _citation(
            title=safe_document["title"],
            version=safe_document["version"],
            section=safe_document.get("section"),
            chunk_index=safe_document["chunk_index"],
            page_numbers=pages,
        )
        cleaned.append({**item, "document": safe_document})
    return cleaned


def _candidate_meets_threshold(
    candidate: dict[str, object], *, min_score: float,
) -> bool:
    try:
        return float(candidate.get("score", 0.0)) >= min_score
    except (TypeError, ValueError):
        return False


def _filter_candidates(
    candidates: list[dict[str, object]],
    *,
    tenant_id: str,
    min_score: float,
) -> list[dict[str, object]]:
    """Enforce tenant-scoped relevance thresholds and candidate deduplication."""
    filtered: list[dict[str, object]] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not _candidate_meets_threshold(candidate, min_score=min_score):
            continue
        document = candidate.get("document")
        if not isinstance(document, dict):
            continue
        if document.get("tenant_id") != tenant_id:
            continue
        chunk_id = document.get("chunk_id")
        if not isinstance(chunk_id, str) or not chunk_id or chunk_id in seen:
            continue
        seen.add(chunk_id)
        filtered.append(candidate)
    return filtered


def _fused_policy_results(
    *,
    semantic: list[dict[str, object]],
    lexical: list[dict[str, object]],
    limit: int,
    tenant_id: str | None = None,
) -> list[dict]:
    safe_semantic = _sanitize_ranking(semantic, tenant_id=tenant_id)
    safe_lexical = _sanitize_ranking(lexical, tenant_id=tenant_id)
    fused = rrf_fuse_rankings(
        {"semantic": safe_semantic, "lexical": safe_lexical},
        rrf_k=60,
        id_field="chunk_id",
    )
    results: list[dict] = []
    seen: set[str] = set()
    for row in fused:
        if len(results) >= limit:
            break
        document = row["document"]
        chunk_id = document["chunk_id"]
        if chunk_id in seen:
            continue
        if tenant_id is not None and document.get("tenant_id") != tenant_id:
            continue
        seen.add(chunk_id)
        semantic_score = row["source_scores"].get("semantic")
        lexical_score = row["source_scores"].get("lexical")
        sources = [name for name in ("semantic", "lexical") if name in row["source_scores"]]
        results.append(
            {
                "tenant_id": document.get("tenant_id"),
                "document_id": document["document_id"],
                "title": document["title"],
                "version": document["version"],
                "filename": document["filename"],
                "section": document["section"],
                "page_start": document.get("page_start"),
                "page_end": document.get("page_end"),
                "page_numbers": document.get("page_numbers", []),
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
            PolicyChunk.tenant_id.label("tenant_id"),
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
    tenant_id = _validate_tenant_id(tenant_id, operation="search")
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

    semantic = _filter_candidates(
        semantic,
        tenant_id=tenant_id,
        min_score=settings.policy_min_semantic_score,
    )
    lexical = _filter_candidates(
        lexical,
        tenant_id=tenant_id,
        min_score=settings.policy_min_lexical_score,
    )
    results = _fused_policy_results(
        semantic=semantic,
        lexical=lexical,
        limit=bounded_limit,
        tenant_id=tenant_id,
    )
    if results:
        logger.info(
            "Policy search for tenant %s returned %d result(s) (semantic=%d lexical=%d lexical_limit=%d)",
            redact_text(tenant_id),
            len(results),
            len(semantic),
            len(lexical),
            lexical_limit,
        )
    else:
        logger.info(
            "Policy search for tenant %s returned insufficient evidence (semantic=%d lexical=%d)",
            redact_text(tenant_id),
            len(semantic),
            len(lexical),
        )
    return results


async def retrieve_policy_evidence(
    session: "AsyncSession",
    *,
    tenant_id: str,
    query: str,
    limit: int = 4,
) -> PolicyEvidenceContext:
    """Controlled tenant-scoped retrieval capability for LangGraph nodes.

    Accepts explicit inputs and returns evidence-backed records only. When no
    chunk meets the relevance threshold, the result is explicitly marked as
    insufficient instead of producing a low-confidence or synthesized answer.
    """
    normalized_tenant = _validate_tenant_id(tenant_id, operation="retrieval")
    normalized_query = query.strip()
    if not normalized_query:
        raise PolicyRAGError("A non-empty policy query is required.")
    evidence = await search_policy(
        session,
        tenant_id=normalized_tenant,
        query=normalized_query,
        limit=limit,
    )
    citations = [
        item["citation"]
        for item in evidence
        if isinstance(item.get("citation"), str) and item["citation"].strip()
    ]
    return PolicyEvidenceContext(
        tenant_id=normalized_tenant,
        query=normalized_query,
        evidence=evidence,
        insufficient_evidence=not evidence,
        status="sufficient" if evidence else "insufficient_evidence",
        citations=citations,
    )
