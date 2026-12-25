import asyncio
import hashlib
import math
import re
from functools import lru_cache
from io import BytesIO

from fastembed import TextEmbedding
from pypdf import PdfReader
from pgvector.sqlalchemy import Vector
from sqlalchemy import select, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.config import settings
from app.shared.models import PolicyChunk, PolicyDocument, new_id


class PolicyRAGError(ValueError):
    pass


@lru_cache(maxsize=1)
def _embedder() -> TextEmbedding:
    """Load one local CPU embedding model and reuse it across requests."""
    return TextEmbedding(model_name=settings.policy_embedding_model)


def _embed_sync(texts: list[str]) -> list[list[float]]:
    vectors = _embedder().embed(texts)
    return [vector.tolist() if hasattr(vector, "tolist") else list(vector) for vector in vectors]


async def _embed(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    try:
        return await asyncio.to_thread(_embed_sync, texts)
    except Exception as exc:
        raise PolicyRAGError("The local embedding model could not create embeddings.") from exc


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
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 40:
        raise PolicyRAGError("The policy document contains too little extractable text.")
    return text


def _chunk_text(text: str, max_chars: int = 1800, overlap: int = 200) -> list[tuple[str | None, str]]:
    sections = re.split(r"(?m)(?=^\s*(?:\d+(?:\.\d+)*[.)]?\s+|(?:section|article)\s+\d+))", text, flags=re.IGNORECASE)
    chunks: list[tuple[str | None, str]] = []
    for section in sections:
        section = section.strip()
        if not section:
            continue
        lines = section.splitlines()
        heading = lines[0][:255] if len(lines) > 1 and len(lines[0]) < 255 else None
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
) -> PolicyDocument:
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
    await session.commit()
    await session.refresh(doc)
    return doc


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
        ranked = (await session.execute(
            select(PolicyChunk, distance.label("distance"))
            .where(PolicyChunk.tenant_id == tenant_id)
            .order_by(distance)
            .limit(bounded_limit)
        )).all()
        scored = [(1.0 - float(distance), row) for row, distance in ranked]
    else:
        rows = (await session.scalars(select(PolicyChunk).where(
            PolicyChunk.tenant_id == tenant_id
        ))).all()
        scored = []
        norm_query = math.sqrt(sum(x*x for x in vector)) or 1.0
        for row in rows:
            if len(row.embedding) != len(vector):
                continue
            norm_row = math.sqrt(sum(x*x for x in row.embedding)) or 1.0
            score = sum(a*b for a, b in zip(vector, row.embedding, strict=True)) / (norm_query * norm_row)
            scored.append((score, row))
        scored.sort(key=lambda item: item[0], reverse=True)
    results = []
    for score, row in scored[:bounded_limit]:
        doc = await session.get(PolicyDocument, row.document_id)
        if doc is None or doc.tenant_id != tenant_id:
            continue
        results.append({
            "document_id": doc.id, "title": doc.title, "version": doc.version,
            "section": row.section, "chunk_id": row.id, "content": row.content,
            "similarity": round(score, 4),
            "citation": f"{doc.title} v{doc.version}" + (f", {row.section}" if row.section else f", chunk {row.chunk_index + 1}"),
        })
    return results
