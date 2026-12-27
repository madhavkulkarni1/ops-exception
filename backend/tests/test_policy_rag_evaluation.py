from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.policy import rag
from app.policy.chunking import chunk_policy_document
from app.policy.extraction import extract_policy_document
from app.shared.config import settings
from app.shared.database import Base
from app.shared.models import PolicyChunk, PolicyDocument

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FULL_POLICY = (FIXTURE_DIR / "ap_policy_full.txt").read_bytes()
DATASET = json.loads((FIXTURE_DIR / "policy_rag_eval_dataset.json").read_text(encoding="utf-8"))
TENANT_POLICY = (
    "Section 1. Tenant B Duplicate Controls\n"
    "Duplicate invoices must be blocked from payment until a human reviewer resolves the issue.\n\n"
    "Section 2. Tenant B Travel Policy\n"
    "Travel costs above 750 require Finance Manager approval before booking.\n"
)


def _deterministic_vector(value: str, dimensions: int | None = None) -> list[float]:
    dims = dimensions or settings.policy_embedding_dimensions
    vector = [0.0] * dims
    for token in re.findall(r"[a-z0-9]+", value.lower()):
        index = int(hashlib.sha256(token.encode()).hexdigest(), 16) % dims
        vector[index] += 1.0
    norm = math.sqrt(sum(component * component for component in vector)) or 1.0
    return [component / norm for component in vector]


@pytest.fixture
async def sqlite_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def _relevance(item: dict, *, expected_sections: list[str], expected_phrase: str | None) -> bool:
    if item.get("section") not in expected_sections:
        return False
    if expected_phrase and expected_phrase not in item.get("content", ""):
        return False
    return True


@pytest.mark.asyncio
async def test_deterministic_policy_rag_evaluation_report(
    sqlite_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measure deterministic retrieval metrics on the labeled policy dataset."""

    def fake_embed(texts: list[str]) -> list[list[float]]:
        return [_deterministic_vector(text) for text in texts]

    monkeypatch.setattr(rag, "_embed_sync", fake_embed)

    extracted = extract_policy_document("ap_policy_full.txt", FULL_POLICY)
    indexed_chunks = chunk_policy_document(extracted)
    k = int(DATASET["k"])

    async with sqlite_factory() as session:
        doc_a = await rag.ingest_policy(
            session,
            tenant_id="tenant_a",
            actor="eval@test.example",
            filename="ap_policy_full.txt",
            title="Apex Full AP Policy",
            version="1.0",
            content=FULL_POLICY,
        )
        doc_b = await rag.ingest_policy(
            session,
            tenant_id="tenant_b",
            actor="eval@test.example",
            filename="tenant_b_policy.txt",
            title="Tenant B Policy",
            version="1.0",
            content=TENANT_POLICY.encode("utf-8"),
        )
        await session.commit()

        total_queries = len(DATASET["queries"])
        recall_sum = 0.0
        precision_sum = 0.0
        mrr_sum = 0.0
        citation_correct = 0
        citation_total = 0
        tenant_isolation_failures = 0
        empty_expected = len(DATASET["empty_queries"])
        empty_correct = 0
        details: list[dict] = []

        stored_chunks = {
            chunk.id: chunk
            for chunk in (await session.scalars(select_chunks())).all()
        }

        for case in DATASET["queries"]:
            results = await rag.search_policy(
                session, tenant_id="tenant_a", query=case["query"], limit=k
            )
            relevant_indexes = {
                chunk.chunk_index
                for chunk in indexed_chunks
                if chunk.section in case["expected_sections"]
                and (
                    not case.get("expected_phrase")
                    or case["expected_phrase"] in chunk.content
                )
            }
            retrieved_ids = [item["chunk_id"] for item in results]
            relevant_retrieved = [
                item for item in results
                if item.get("chunk_index") in relevant_indexes
                and _relevance(
                    item,
                    expected_sections=case["expected_sections"],
                    expected_phrase=case.get("expected_phrase"),
                )
            ]
            recall = (
                len(relevant_retrieved) / len(relevant_indexes) if relevant_indexes else 0.0
            )
            precision = len(relevant_retrieved) / k
            first_rank = next(
                (
                    rank
                    for rank, item in enumerate(results, start=1)
                    if item in relevant_retrieved
                ),
                0,
            )
            reciprocal_rank = 1.0 / first_rank if first_rank else 0.0
            recall_sum += recall
            precision_sum += precision
            mrr_sum += reciprocal_rank

            for item in results:
                citation_total += 1
                if item.get("tenant_id") != "tenant_a" or item.get("document_id") != doc_a.document.id:
                    tenant_isolation_failures += 1
                    continue
                chunk = stored_chunks.get(item["chunk_id"])
                expected_citation = (
                    f"{doc_a.document.title} v{doc_a.document.version}, {chunk.section}"
                    if chunk is not None and chunk.section
                    else ""
                )
                if (
                    chunk is not None
                    and item["chunk_id"] == chunk.id
                    and item["document_id"] == doc_a.document.id
                    and item["filename"] == doc_a.document.original_filename
                    and item["chunk_index"] == chunk.chunk_index
                    and item["section"] == chunk.section
                    and item["content"] == chunk.content
                    and item["citation"] == expected_citation
                ):
                    citation_correct += 1

            details.append({
                "id": case["id"],
                "query": case["query"],
                "result_ids": retrieved_ids,
                "relevant_retrieved": len(relevant_retrieved),
                "recall_at_k": round(recall, 4),
                "precision_at_k": round(precision, 4),
                "reciprocal_rank": round(reciprocal_rank, 4),
            })

        for query in DATASET["empty_queries"]:
            results = await rag.search_policy(
                session, tenant_id="tenant_a", query=query, limit=k
            )
            if results == []:
                empty_correct += 1
            else:
                tenant_isolation_failures += sum(
                    1 for item in results if item.get("tenant_id") != "tenant_a"
                )

        # Negative tenant queries must never return another tenant's chunk.
        for tenant_id, query in (
            ("tenant_b", "purchase order variance approval"),
            ("tenant_c", DATASET["queries"][0]["query"]),
        ):
            results = await rag.search_policy(
                session, tenant_id=tenant_id, query=query, limit=k
            )
            tenant_isolation_failures += sum(
                1 for item in results if item.get("tenant_id") != tenant_id
            )
            if tenant_id == "tenant_c" and results:
                tenant_isolation_failures += len(results)
            if tenant_id == "tenant_b":
                tenant_isolation_failures += sum(
                    1 for item in results if item.get("document_id") != doc_b.document.id
                )

        metrics = {
            "dataset_size": total_queries,
            "empty_queries": empty_expected,
            "k": k,
            "recall_at_k": round(recall_sum / total_queries, 4),
            "precision_at_k": round(precision_sum / total_queries, 4),
            "mrr": round(mrr_sum / total_queries, 4),
            "citation_correctness": round(
                citation_correct / citation_total if citation_total else 0.0, 4
            ),
            "tenant_isolation_failures": tenant_isolation_failures,
            "empty_result_behavior": round(empty_correct / empty_expected, 4),
            "citation_checked": citation_total,
            "details": details,
        }
        print("\nRAG_EVAL_REPORT " + json.dumps(metrics, ensure_ascii=False, sort_keys=True))

        assert tenant_isolation_failures == 0
        assert empty_correct == empty_expected
        assert citation_total > 0
        assert citation_correct == citation_total
        assert metrics["recall_at_k"] >= 0.75
        assert metrics["precision_at_k"] >= 0.20
        assert metrics["mrr"] >= 0.60


def select_chunks():
    from sqlalchemy import select

    return select(PolicyChunk).join(
        PolicyDocument, PolicyChunk.document_id == PolicyDocument.id
    ).where(PolicyDocument.tenant_id == "tenant_a")
