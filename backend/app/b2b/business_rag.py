"""Tenant-scoped RAG over persisted invoices and purchase orders.

Uses the same local Ollama embedding model at ingestion and query time, stored
in a dedicated 768-dimension table so PostgreSQL HNSW indexes never mix
dimensions with the 1536-dimension policy chunks. Exact financial values and
statuses always come from structured SQL, not from generated text.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.config import redact_text, settings
from app.shared.database import is_postgres_url
from app.shared.models import (
    BusinessRAGChunk768,
    Invoice,
    InvoiceLine,
    PurchaseOrder,
    PurchaseOrderLine,
    new_id,
)
from app.shared.ollama import OllamaClientError, chat_completion, embed_texts

_CHUNK_SIZE = 900


def _chunk_text(content: str, *, size: int = _CHUNK_SIZE) -> list[str]:
    words = content.split()
    chunks: list[str] = []
    current: list[str] = []
    length = 0
    for word in words:
        if length + len(word) + 1 > size and current:
            chunks.append(" ".join(current))
            current = []
            length = 0
        current.append(word)
        length += len(word) + 1
    if current:
        chunks.append(" ".join(current))
    return chunks or [content]


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        return 0.0
    numerator = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return numerator / (left_norm * right_norm)


async def _embed_batch(texts: list[str]) -> list[list[float]]:
    return await embed_texts(
        texts,
        model=settings.ollama_embed_model,
        expected_dimensions=settings.ollama_embed_dimensions,
    )


async def index_business_chunks(
    session: AsyncSession,
    *,
    tenant_id: str,
    entity_type: str,
    entity_id: str,
    sections: list[tuple[str, str]],
) -> int:
    """Embed and upsert chunks for one business entity; replaces prior chunks."""
    if entity_type not in ("invoice", "purchase_order"):
        raise ValueError("Unsupported business RAG entity type.")
    # Unique index covers (tenant, entity, chunk_index, model), so chunk indices
    # are assigned sequentially across all sections of the entity.
    prepared: list[tuple[int, str, str, str]] = []
    for section, body in sections:
        text_value = redact_text(body)
        if not text_value.strip():
            continue
        for content in _chunk_text(text_value):
            prepared.append(
                (
                    len(prepared),
                    section,
                    content,
                    hashlib.sha256(content.encode()).hexdigest(),
                )
            )
    if not prepared:
        return 0

    embeddings = await _embed_batch([entry[2] for entry in prepared])
    existing = (
        await session.scalars(
            select(BusinessRAGChunk768).where(
                BusinessRAGChunk768.tenant_id == tenant_id,
                BusinessRAGChunk768.entity_type == entity_type,
                BusinessRAGChunk768.entity_id == entity_id,
            )
        )
    ).all()
    by_index = {row.chunk_index: row for row in existing}
    keep: set[int] = set()
    for (chunk_index, section, content, digest), vector in zip(prepared, embeddings, strict=True):
        row = by_index.get(chunk_index)
        if row is None:
            row = BusinessRAGChunk768(
                id=new_id("rag"),
                tenant_id=tenant_id,
                entity_type=entity_type,
                entity_id=entity_id,
                chunk_index=chunk_index,
            )
            session.add(row)
        row.section = section
        row.content = content
        row.content_hash = digest
        row.embedding_model = settings.ollama_embed_model
        row.embedding_provider = "ollama"
        row.embedding = vector
        keep.add(chunk_index)
    for chunk_index, row in by_index.items():
        if chunk_index not in keep:
            await session.delete(row)
    await session.commit()
    return len(prepared)


def invoice_sections(invoice: Invoice, lines: list[InvoiceLine]) -> list[tuple[str, str]]:
    header = (
        f"Supplier invoice document: bill {invoice.bill_number}, "
        f"supplier invoice number {invoice.supplier_invoice_number or 'unknown'}, "
        f"vendor {invoice.vendor_name}, PO reference {invoice.po_number or 'none'}, "
        f"currency {invoice.currency}, invoice date {invoice.invoice_date}, "
        f"due date {invoice.due_date}, supplier GSTIN {invoice.supplier_gstin or 'unknown'}, "
        f"buyer {invoice.buyer_name or 'unknown'}, buyer GSTIN {invoice.buyer_gstin or 'unknown'}."
    )
    totals = (
        f"Invoice financial totals: subtotal {invoice.subtotal}, tax {invoice.tax_amount}, "
        f"total {invoice.amount} {invoice.currency}. Status {invoice.status}, "
        f"validation {invoice.validation_status}, extraction {invoice.extraction_status}, "
        f"match {invoice.match_status}, review {invoice.review_status}."
    )
    line_texts = [
        f"Line {line.line_number}: item {line.item_code or line.sku or 'unspecified'}, "
        f"description {line.description or 'unspecified'}, quantity {line.quantity}, "
        f"unit price {line.unit_price}, tax rate {line.tax_rate}, "
        f"subtotal {line.subtotal}, tax {line.tax_amount}, total {line.line_total}."
        for line in lines
    ]
    sections = [("header", header), ("totals", totals)]
    sections.extend(("line_items", item) for item in line_texts)
    return sections


def purchase_order_sections(po: PurchaseOrder, lines: list[PurchaseOrderLine]) -> list[tuple[str, str]]:
    header = (
        f"Purchase order {po.po_number}: currency {po.currency}, status {po.status}, "
        f"order date {po.order_date}, expected date {po.expected_date}, "
        f"authorized amount {po.authorized_amount}, subtotal {po.subtotal}, "
        f"tax {po.tax_amount}, total {po.total_amount}, notes {po.notes or 'none'}."
    )
    line_texts = [
        f"PO line {line.line_number or line.id}: item {line.item_code or line.sku or 'unspecified'}, "
        f"description {line.description or 'unspecified'}, ordered qty {line.ordered_qty}, "
        f"accepted qty {line.accepted_qty}, rejected qty {line.rejected_qty}, "
        f"unit price {line.unit_price}, tax rate {line.tax_rate}, "
        f"line total {line.line_total}, delivery date {line.delivery_date}."
        for line in lines
    ]
    sections = [("header", header)]
    sections.extend(("line_items", item) for item in line_texts)
    return sections


async def index_invoice_from_db(
    session: AsyncSession, *, tenant_id: str, invoice_id: str
) -> int:
    invoice = await session.scalar(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.tenant_id == tenant_id)
    )
    if invoice is None:
        return 0
    lines = (
        await session.scalars(
            select(InvoiceLine)
            .where(InvoiceLine.invoice_id == invoice.id)
            .order_by(InvoiceLine.line_number)
        )
    ).all()
    return await index_business_chunks(
        session,
        tenant_id=tenant_id,
        entity_type="invoice",
        entity_id=invoice.id,
        sections=invoice_sections(invoice, lines),
    )


async def index_purchase_order_from_db(
    session: AsyncSession, *, tenant_id: str, po_id: str
) -> int:
    po = await session.scalar(
        select(PurchaseOrder).where(PurchaseOrder.id == po_id, PurchaseOrder.tenant_id == tenant_id)
    )
    if po is None:
        return 0
    lines = (
        await session.scalars(
            select(PurchaseOrderLine).where(PurchaseOrderLine.po_id == po.id)
        )
    ).all()
    return await index_business_chunks(
        session,
        tenant_id=tenant_id,
        entity_type="purchase_order",
        entity_id=po.id,
        sections=purchase_order_sections(po, lines),
    )


async def search_business_chunks(
    session: AsyncSession,
    *,
    tenant_id: str,
    question: str,
    limit: int = 5,
    entity_type: str | None = None,
) -> list[dict[str, Any]]:
    query_vectors = await _embed_batch([question])
    vector = query_vectors[0]
    filters = [BusinessRAGChunk768.tenant_id == tenant_id]
    if entity_type:
        filters.append(BusinessRAGChunk768.entity_type == entity_type)
    stmt = select(BusinessRAGChunk768).where(*filters)

    if is_postgres_url(settings.database_url):
        # PostgreSQL uses the 768-dim HNSW cosine index and applies every
        # caller-supplied scope predicate before ranking.
        distance = BusinessRAGChunk768.embedding.cosine_distance(vector)
        ranked = (
            await session.execute(
                select(BusinessRAGChunk768, distance.label("distance"))
                .where(*filters)
                .order_by(distance)
                .limit(limit)
            )
        ).all()
        return [
            {
                "entity_type": row.entity_type,
                "entity_id": row.entity_id,
                "section": row.section,
                "content": row.content,
                "similarity": round(1.0 - float(score), 4),
                "embedding_model": row.embedding_model,
            }
            for row, score in ranked
        ]

    rows = (await session.scalars(stmt)).all()
    if not rows:
        return []
    scored = [
        (row, _cosine_similarity(vector, _as_vector(row.embedding))) for row in rows
    ]
    scored.sort(key=lambda entry: entry[1], reverse=True)
    return [
        {
            "entity_type": row.entity_type,
            "entity_id": row.entity_id,
            "section": row.section,
            "content": row.content,
            "similarity": round(score, 4),
            "embedding_model": row.embedding_model,
        }
        for row, score in scored[:limit]
    ]


def _as_vector(value: Any) -> list[float]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


async def structured_facts(
    session: AsyncSession, *, tenant_id: str, limit: int = 25
) -> dict[str, Any]:
    """Exact SQL-derived financial values and statuses (never LLM-derived)."""
    invoices = (
        await session.scalars(
            select(Invoice)
            .where(Invoice.tenant_id == tenant_id)
            .order_by(Invoice.created_at.desc())
            .limit(limit)
        )
    ).all()
    purchase_orders = (
        await session.scalars(
            select(PurchaseOrder)
            .where(PurchaseOrder.tenant_id == tenant_id)
            .order_by(PurchaseOrder.created_at.desc())
            .limit(limit)
        )
    ).all()
    return {
        "invoices": [
            {
                "invoice_id": row.id,
                "bill_number": row.bill_number,
                "supplier_invoice_number": row.supplier_invoice_number,
                "vendor_name": row.vendor_name,
                "po_number": row.po_number,
                "currency": row.currency,
                "subtotal": str(row.subtotal) if row.subtotal is not None else None,
                "tax_amount": str(row.tax_amount) if row.tax_amount is not None else None,
                "amount": str(row.amount),
                "status": row.status,
                "validation_status": row.validation_status,
                "match_status": row.match_status,
            }
            for row in invoices
        ],
        "purchase_orders": [
            {
                "po_id": row.id,
                "po_number": row.po_number,
                "currency": row.currency,
                "authorized_amount": str(row.authorized_amount),
                "total_amount": str(row.total_amount),
                "status": row.status,
            }
            for row in purchase_orders
        ],
    }


async def business_rag_query(
    session: AsyncSession,
    *,
    tenant_id: str,
    question: str,
    limit: int = 5,
    entity_type: str | None = None,
) -> dict[str, Any]:
    """Return grounded chunks, exact SQL facts, and an optional grounded answer."""
    facts = await structured_facts(session, tenant_id=tenant_id)
    try:
        chunks = await search_business_chunks(
            session,
            tenant_id=tenant_id,
            question=question,
            limit=limit,
            entity_type=entity_type,
        )
    except OllamaClientError as exc:
        return {
            "question": redact_text(question),
            "embedding_model": settings.ollama_embed_model,
            "chunks": [],
            "structured_facts": facts,
            "answer": None,
            "warning": str(exc),
        }

    answer: str | None = None
    context = "\n".join(item["content"] for item in chunks)
    if context:
        system = (
            "You answer questions about purchase orders and supplier invoices using only "
            "the provided context and exact SQL facts. Quote exact amounts and statuses "
            "from the SQL facts. If the answer is not present, say so. Never invent values."
        )
        user = (
            f"SQL facts: {json.dumps(facts, default=str)}\n"
            f"Retrieved document excerpts:\n{redact_text(context)[:8000]}\n"
            f"Question: {redact_text(question)[:1000]}"
        )
        try:
            answer = await chat_completion(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ]
            )
        except OllamaClientError:
            answer = None

    return {
        "question": redact_text(question),
        "embedding_model": settings.ollama_embed_model,
        "chunks": chunks,
        "structured_facts": facts,
        "answer": answer,
    }


async def delete_business_chunks(
    session: AsyncSession, *, tenant_id: str, entity_type: str, entity_id: str
) -> None:
    await session.execute(
        delete(BusinessRAGChunk768).where(
            BusinessRAGChunk768.tenant_id == tenant_id,
            BusinessRAGChunk768.entity_type == entity_type,
            BusinessRAGChunk768.entity_id == entity_id,
        )
    )
    await session.commit()
