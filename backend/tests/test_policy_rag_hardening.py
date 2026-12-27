from __future__ import annotations

import hashlib
import io
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.policy import rag
from app.shared.config import settings
from app.shared.database import Base, normalize_async_database_url
from app.shared.models import PolicyChunk, PolicyDocument
from app.workflow.investigation import (
    InvestigationModelError,
    InvestigationRequest,
    build_investigation_prompt,
    parse_investigation_response,
)

FIXTURE_POLICY = (Path(__file__).parent / "fixtures" / "ap_policy_test.txt").read_text(
    encoding="utf-8-sig"
)
UPDATED_POLICY = (
    "Section 1. Travel and Expense Policy\n"
    "Travel bookings above 500 require Finance Manager approval before purchase.\n\n"
    "Section 2. Petty Cash Policy\n"
    "Petty cash vouchers need a receipt and supervisor review.\n"
)
PDF_PAGES = [
    ("1. Purpose", "This policy explains purchase order handling requirements for invoices."),
    ("2. Approval Limits", "Amounts above five thousand require manager approval before payment."),
]
POSTGRES_TEST_URL = os.getenv("TEST_POSTGRES_DATABASE_URL")


def _make_two_page_pdf() -> bytes:
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(612, 792))
    for heading, body in PDF_PAGES:
        pdf.drawString(72, 720, heading)
        pdf.drawString(72, 700, body)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _deterministic_vector(value: str, dimensions: int | None = None) -> list[float]:
    dims = dimensions or settings.policy_embedding_dimensions
    vector = [0.0] * dims
    for token in re.findall(r"[a-z0-9]+", value.lower()):
        index = int(hashlib.sha256(token.encode()).hexdigest(), 16) % dims
        vector[index] += 1.0
    norm = math.sqrt(sum(component * component for component in vector)) or 1.0
    return [component / norm for component in vector]


@pytest.fixture
def fake_embed(monkeypatch: pytest.MonkeyPatch):
    def _fake(texts: list[str]) -> list[list[float]]:
        return [_deterministic_vector(text) for text in texts]

    monkeypatch.setattr(rag, "_embed_sync", _fake)
    return _fake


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


async def _ingest(
    session: AsyncSession,
    *,
    tenant_id: str = "tenant_a",
    filename: str = "ap_policy_test.txt",
    title: str = "Apex Accounts Payable Policy",
    version: str = "1.0",
    content: bytes | None = None,
):
    return await rag.ingest_policy(
        session,
        tenant_id=tenant_id,
        actor="admin@test.example",
        filename=filename,
        title=title,
        version=version,
        content=content if content is not None else FIXTURE_POLICY.encode("utf-8"),
    )


async def _chunk_count(session: AsyncSession, document_id: str) -> int:
    return int(await session.scalar(
        select(func.count()).select_from(PolicyChunk)
        .where(PolicyChunk.document_id == document_id)
    ) or 0)


@pytest.mark.asyncio
async def test_reingest_changed_content_replaces_chunks_atomically(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
) -> None:
    async with sqlite_factory() as session:
        first = await _ingest(session)
        await session.commit()
        first_id = first.document.id
        first_chunk_ids = set((await session.scalars(
            select(PolicyChunk.id).where(PolicyChunk.document_id == first_id)
        )).all())
        assert first_chunk_ids

        second = await _ingest(
            session,
            version="2.0",
            content=UPDATED_POLICY.encode("utf-8"),
        )
        await session.commit()

        assert second.document.id == first_id
        assert second.document.version == "2.0"
        assert second.document.status == "indexed"
        documents = (await session.scalars(select(PolicyDocument))).all()
        assert len(documents) == 1
        chunks = (await session.scalars(
            select(PolicyChunk).where(PolicyChunk.document_id == first_id)
        )).all()
        assert len(chunks) == second.chunk_count
        assert set(chunk.id for chunk in chunks).isdisjoint(first_chunk_ids)
        assert all("Purchase Order Variance" not in chunk.content for chunk in chunks)
        assert any("Travel and Expense Policy" in chunk.content for chunk in chunks)

        results = await rag.search_policy(
            session, tenant_id="tenant_a", query="petty cash receipt supervisor", limit=5
        )
        assert results
        assert results[0]["document_id"] == first_id
        assert "Petty Cash Policy" in results[0]["content"]


@pytest.mark.asyncio
async def test_embedding_failure_preserves_existing_chunks_and_reports_failure(
    sqlite_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with sqlite_factory() as session:
        first = await _ingest(session)
        await session.commit()
        document_id = first.document.id
        original_sha = first.document.sha256
        original_chunks = await _chunk_count(session, document_id)

        def failing_embed(texts: list[str]) -> list[list[float]]:
            raise RuntimeError("embedding backend offline")

        monkeypatch.setattr(rag, "_embed_sync", failing_embed)
        with pytest.raises(rag.PolicyRAGError, match="could not create embeddings"):
            await _ingest(
                session,
                version="2.0",
                content=UPDATED_POLICY.encode("utf-8"),
            )

        session.expire_all()
        document = await session.get(PolicyDocument, document_id)
        assert document is not None
        assert document.status == "indexed"
        assert document.sha256 == original_sha
        assert document.version == "1.0"
        assert await _chunk_count(session, document.id) == original_chunks
        assert len((await session.scalars(select(PolicyDocument))).all()) == 1

        # A new document that cannot be embedded must not be stored as indexed.
        with pytest.raises(rag.PolicyRAGError, match="could not create embeddings"):
            await _ingest(
                session,
                filename="other_policy.txt",
                title="Other Policy",
                content=UPDATED_POLICY.encode("utf-8"),
            )
        assert len((await session.scalars(select(PolicyDocument))).all()) == 1


@pytest.mark.asyncio
async def test_incomplete_embedding_batch_is_rejected_explicitly(
    sqlite_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch,
) -> None:
    def short_batch(texts: list[str]) -> list[list[float]]:
        return [_deterministic_vector(texts[0])]

    monkeypatch.setattr(rag, "_embed_sync", short_batch)
    async with sqlite_factory() as session:
        with pytest.raises(rag.PolicyRAGError, match="incomplete embedding batch"):
            await _ingest(session)
        assert (await session.scalars(select(PolicyDocument))).all() == []


@pytest.mark.asyncio
async def test_partial_chunk_write_rolls_back_and_keeps_previous_chunks(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with sqlite_factory() as session:
        first = await _ingest(session)
        await session.commit()
        document_id = first.document.id
        original_chunk_ids = set((await session.scalars(
            select(PolicyChunk.id).where(PolicyChunk.document_id == document_id)
        )).all())

        async def partial_write(
            session: AsyncSession,
            *,
            document: PolicyDocument,
            tenant_id: str,
            chunks,
            embeddings,
        ) -> int:
            await session.execute(delete(PolicyChunk).where(
                PolicyChunk.document_id == document.id
            ))
            session.add(PolicyChunk(
                id="pch_partial",
                tenant_id=tenant_id,
                document_id=document.id,
                chunk_index=0,
                section="Partial",
                content="Partial write that must be rolled back.",
                embedding=embeddings[0],
            ))
            await session.flush()
            raise RuntimeError("simulated partial indexing failure")

        monkeypatch.setattr(rag, "_persist_policy_chunks", partial_write)
        with pytest.raises(rag.PolicyRAGError, match="not marked as indexed"):
            await _ingest(
                session,
                version="2.0",
                content=UPDATED_POLICY.encode("utf-8"),
            )

        session.expire_all()
        document = await session.get(PolicyDocument, document_id)
        assert document is not None
        assert document.status == "indexed"
        assert document.version == "1.0"
        current_chunks = set((await session.scalars(
            select(PolicyChunk.id).where(PolicyChunk.document_id == document_id)
        )).all())
        assert current_chunks == original_chunk_ids
        assert "pch_partial" not in current_chunks


@pytest.mark.asyncio
async def test_incomplete_previous_ingestion_is_recovered_on_reupload(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
) -> None:
    async with sqlite_factory() as session:
        content = FIXTURE_POLICY.encode("utf-8")
        doc = PolicyDocument(
            id="pdoc_incomplete",
            tenant_id="tenant_a",
            title="Apex Accounts Payable Policy",
            original_filename="ap_policy_test.txt",
            sha256=hashlib.sha256(content).hexdigest(),
            version="1.0",
            status="processing",
            uploaded_by="admin@test.example",
            created_at=datetime.now(timezone.utc),
        )
        session.add(doc)
        await session.commit()

        result = await _ingest(session)
        await session.commit()
        assert result.document.id == "pdoc_incomplete"
        assert result.document.status == "indexed"
        assert await _chunk_count(session, "pdoc_incomplete") == result.chunk_count
        assert result.chunk_count > 0


@pytest.mark.asyncio
async def test_tenant_id_is_required_for_ingestion_and_retrieval(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
) -> None:
    async with sqlite_factory() as session:
        with pytest.raises(rag.PolicyRAGError, match="tenant_id is required"):
            await _ingest(session, tenant_id="  ")
        with pytest.raises(rag.PolicyRAGError, match="tenant_id is required"):
            await rag.search_policy(session, tenant_id="", query="variance policy")
        with pytest.raises(rag.PolicyRAGError, match="tenant_id is required"):
            await rag.retrieve_policy_evidence(session, tenant_id=" ", query="policy")


@pytest.mark.asyncio
async def test_tenant_isolation_at_semantic_lexical_fusion_and_final_stages(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
) -> None:
    async with sqlite_factory() as session:
        result_a = await _ingest(session, tenant_id="tenant_a")
        result_b = await _ingest(session, tenant_id="tenant_b", title="Tenant B Policy")
        await session.commit()

        for tenant_id, own_doc in (
            ("tenant_a", result_a.document),
            ("tenant_b", result_b.document),
        ):
            results = await rag.search_policy(
                session, tenant_id=tenant_id, query="purchase order variance approval", limit=10
            )
            assert results
            assert all(item["tenant_id"] == tenant_id for item in results)
            assert all(item["document_id"] == own_doc.id for item in results)

        # A chunk row claiming tenant B but linked to tenant A's document must fail closed.
        session.add(PolicyChunk(
            id="pch_cross_final",
            tenant_id="tenant_b",
            document_id=result_a.document.id,
            chunk_index=99,
            section="6. Duplicate Invoice Policy",
            content="Tenant B should never retrieve this cross-tenant chunk.",
            embedding=_deterministic_vector("purchase order variance approval"),
            created_at=datetime.now(timezone.utc),
        ))
        await session.commit()
        results_b = await rag.search_policy(
            session, tenant_id="tenant_b", query="purchase order variance approval", limit=10
        )
        assert all(item["chunk_id"] != "pch_cross_final" for item in results_b)
        assert all(item["tenant_id"] == "tenant_b" for item in results_b)

        valid_doc = {
            "tenant_id": "tenant_b",
            "chunk_id": "pch_valid",
            "document_id": result_b.document.id,
            "title": "Tenant B Policy",
            "version": "1.0",
            "filename": "ap_policy_test.txt",
            "section": "Section 1",
            "chunk_index": 0,
            "content": "Tenant B only content.",
            "citation": "Tenant B Policy v1.0, Section 1",
        }
        cross_tenant = dict(valid_doc, chunk_id="pch_other", tenant_id="tenant_a")
        fused = rag._fused_policy_results(
            semantic=[
                {"document": valid_doc, "score": 0.9},
                {"document": cross_tenant, "score": 0.9},
            ],
            lexical=[],
            limit=5,
            tenant_id="tenant_b",
        )
        assert [item["chunk_id"] for item in fused] == ["pch_valid"]

        low_confidence = await rag.retrieve_policy_evidence(
            session,
            tenant_id="tenant_a",
            query="weather forecast on mars",
        )
        assert low_confidence.insufficient_evidence is True
        assert low_confidence.status == "insufficient_evidence"
        assert low_confidence.evidence == []
        assert low_confidence.citations == []


@pytest.mark.asyncio
async def test_relevance_threshold_and_deduplication_filter_results() -> None:
    document = {
        "tenant_id": "tenant_a",
        "chunk_id": "chunk_a",
        "document_id": "doc_a",
        "title": "Policy",
        "version": "1.0",
        "filename": "policy.txt",
        "section": "Section 1",
        "chunk_index": 0,
        "content": "Approval requirement.",
    }
    low = {"document": document, "score": 0.1}
    high = {"document": document, "score": 0.8}
    duplicate = {"document": dict(document, citation="forged"), "score": 0.7}
    assert rag._filter_candidates(
        [low, high, duplicate], tenant_id="tenant_a", min_score=0.35
    ) == [high]
    assert rag._filter_candidates([high], tenant_id="tenant_b", min_score=0.1) == []


@pytest.mark.asyncio
async def test_retrieval_respects_configured_thresholds(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with sqlite_factory() as session:
        await _ingest(session)
        await session.commit()
        monkeypatch.setattr(rag.settings, "policy_min_semantic_score", 5.0)
        monkeypatch.setattr(rag.settings, "policy_min_lexical_score", 1e9)
        results = await rag.search_policy(
            session, tenant_id="tenant_a", query="purchase order variance approval"
        )
        assert results == []


@pytest.mark.asyncio
async def test_citation_metadata_survives_ingestion_retrieval_and_pages(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
) -> None:
    async with sqlite_factory() as session:
        result = await _ingest(session)
        await session.commit()
        results = await rag.search_policy(
            session, tenant_id="tenant_a", query="What approval is required for a 7% PO variance?"
        )
        assert results
        top = results[0]
        assert top["document_id"] == result.document.id
        assert top["filename"] == "ap_policy_test.txt"
        assert top["title"] == "Apex Accounts Payable Policy"
        assert top["version"] == "1.0"
        assert top["chunk_id"]
        assert isinstance(top["chunk_index"], int)
        assert top["section"]
        assert top["citation"] == (
            f"Apex Accounts Payable Policy v1.0, {top['section']}"
        )

        pdf_doc = await rag.ingest_policy(
            session,
            tenant_id="tenant_a",
            actor="admin@test.example",
            filename="page-policy.pdf",
            title="Page Policy",
            version="1.0",
            content=_make_two_page_pdf(),
        )
        await session.commit()
        pdf_results = await rag.search_policy(
            session,
            tenant_id="tenant_a",
            query="manager approval above five thousand",
            limit=5,
        )
        pdf_hit = next(
            item for item in pdf_results if item["document_id"] == pdf_doc.document.id
        )
        assert pdf_hit["page_numbers"]
        assert 2 in pdf_hit["page_numbers"]
        assert pdf_hit["page_start"] <= pdf_hit["page_end"]
        assert "page" in pdf_hit["citation"]
        assert pdf_hit["filename"] == "page-policy.pdf"
        assert pdf_hit["section"] == "2. Approval Limits"
        assert "page" not in pdf_hit["section"].lower()

        stored_chunk = await session.scalar(
            select(PolicyChunk).where(
                PolicyChunk.document_id == pdf_doc.document.id,
                PolicyChunk.chunk_index == pdf_hit["chunk_index"],
            )
        )
        assert stored_chunk is not None
        stored_section, stored_pages = rag._decode_chunk_metadata(stored_chunk.section)
        assert stored_section == "2. Approval Limits"
        assert stored_pages == pdf_hit["page_numbers"]
        assert stored_chunk.section != stored_section


@pytest.mark.asyncio
async def test_invalid_or_missing_citation_metadata_is_not_returned_or_cited() -> None:
    base = {
        "tenant_id": "tenant_a",
        "chunk_id": "chunk_a",
        "document_id": "doc_a",
        "title": "Policy",
        "version": "1.0",
        "filename": "policy.txt",
        "section": "Section 1",
        "chunk_index": 0,
        "content": "Policy content.",
    }
    missing_filename = {key: value for key, value in base.items() if key != "filename"}
    missing_content = dict(base, content="  ")
    invalid_index = dict(base, chunk_index=-1)
    invalid_pages = dict(base, page_numbers=["page two"])
    for broken in (missing_filename, missing_content, invalid_index, invalid_pages):
        assert rag._fused_policy_results(
            semantic=[{"document": broken, "score": 0.9}],
            lexical=[],
            limit=5,
        ) == []

    # A forged citation string is rebuilt from validated metadata.
    valid = dict(base, citation="Forged Policy v99.9, Fake Section")
    results = rag._fused_policy_results(
        semantic=[{"document": valid, "score": 0.9}], lexical=[], limit=5
    )
    assert results[0]["citation"] == "Policy v1.0, Section 1"

    # Missing policy citation metadata is excluded from LangGraph prompt and allowlist.
    invalid_evidence = {
        "citation": "Policy v1.0, Section 1",
        "document_id": "doc_a",
        "chunk_id": "",
        "section": "Section 1",
        "content": "Policy content.",
    }
    request = InvestigationRequest(
        state={"requires_hitl": True, "reason_codes": ["amount_drift"]},
        evidence_bundle={"evidence_items": []},
        policy_evidence=[invalid_evidence],
    )
    prompt = build_investigation_prompt(request)
    assert invalid_evidence["citation"] not in prompt.split('"allowed_policy_citations"')[1].split("]")[0]
    response = (
        '{"exception_summary": "Variance requires review.", "evidence": [], '
        '"policy_citations": [{"citation": "Policy v1.0, Section 1", "section": "Section 1", '
        '"excerpt": ""}], "facts": [], "assumptions": [], "risk_assessment": "Medium", '
        '"recommended_next_action": "Hold for human review.", "missing_evidence": []}'
    )
    with pytest.raises(InvestigationModelError, match="Fabricated or out-of-scope"):
        parse_investigation_response(response, request, model="test-model")


@pytest.mark.asyncio
async def test_retrieve_policy_evidence_returns_tenant_scoped_evidence(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
) -> None:
    async with sqlite_factory() as session:
        result = await _ingest(session)
        await session.commit()
        context = await rag.retrieve_policy_evidence(
            session,
            tenant_id="tenant_a",
            query="What approval is required for a 7% PO variance?",
            limit=4,
        )
        assert context.tenant_id == "tenant_a"
        assert context.insufficient_evidence is False
        assert context.status == "sufficient"
        assert context.evidence
        assert all(item["document_id"] == result.document.id for item in context.evidence)
        assert context.citations == [item["citation"] for item in context.evidence]

        other = await rag.retrieve_policy_evidence(
            session,
            tenant_id="tenant_b",
            query="What approval is required for a 7% PO variance?",
            limit=4,
        )
        assert other.insufficient_evidence is True
        assert other.status == "insufficient_evidence"
        assert other.evidence == []
        assert other.citations == []


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set TEST_POSTGRES_DATABASE_URL to run PostgreSQL verification.",
)
@pytest.mark.asyncio
async def test_postgres_pgvector_lexical_reingest_and_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert POSTGRES_TEST_URL is not None
    db_url = normalize_async_database_url(POSTGRES_TEST_URL)
    schema = "policy_rag_stage4_verify"
    admin_engine = create_async_engine(db_url)
    async with admin_engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public"))
        await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(
        db_url,
        connect_args={"server_settings": {"search_path": f"{schema}, public"}},
    )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(rag, "_embed_sync", lambda texts: [
        _deterministic_vector(text) for text in texts
    ])
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync_conn: Base.metadata.create_all(
                    sync_conn.execution_options(schema_translate_map={None: schema})
                )
            )
        async with factory() as session:
            first = await _ingest(session)
            await session.commit()
            document_id = first.document.id
            old_chunk_ids = set((await session.scalars(
                select(PolicyChunk.id).where(PolicyChunk.document_id == document_id)
            )).all())

            results = await rag.search_policy(
                session,
                tenant_id="tenant_a",
                query=(
                    "purchase order variance procurement manager approval"
                ),
                limit=5,
            )
            assert results
            assert all(item["tenant_id"] == "tenant_a" for item in results)
            assert all(item["document_id"] == document_id for item in results)
            assert any("semantic" in item["retrieval_sources"] for item in results)
            assert any("lexical" in item["retrieval_sources"] for item in results)
            assert await rag.search_policy(
                session,
                tenant_id="tenant_b",
                query="purchase order variance procurement manager approval",
            ) == []

            updated_content = UPDATED_POLICY.encode("utf-8")
            second = await _ingest(
                session, version="2.0", content=updated_content
            )
            await session.commit()
            assert second.document.id == document_id
            assert second.document.status == "indexed"
            assert second.document.version == "2.0"
            new_chunk_ids = set((await session.scalars(
                select(PolicyChunk.id).where(PolicyChunk.document_id == document_id)
            )).all())
            assert new_chunk_ids.isdisjoint(old_chunk_ids)
            assert len(new_chunk_ids) == second.chunk_count

            with pytest.raises(rag.PolicyRAGError, match="already been uploaded"):
                await _ingest(session, version="2.0", content=updated_content)

            new_sha = hashlib.sha256(updated_content).hexdigest()

            async def partial_write(
                session: AsyncSession,
                *,
                document: PolicyDocument,
                tenant_id: str,
                chunks,
                embeddings,
            ) -> int:
                await session.execute(delete(PolicyChunk).where(
                    PolicyChunk.document_id == document.id
                ))
                session.add(PolicyChunk(
                    id="pch_pg_partial",
                    tenant_id=tenant_id,
                    document_id=document.id,
                    chunk_index=0,
                    section="Partial",
                    content="Partial write that must roll back.",
                    embedding=embeddings[0],
                ))
                await session.flush()
                raise RuntimeError("simulated PostgreSQL partial indexing failure")

            monkeypatch.setattr(rag, "_persist_policy_chunks", partial_write)
            with pytest.raises(rag.PolicyRAGError, match="not marked as indexed"):
                await _ingest(
                    session,
                    version="3.0",
                    content=(
                        "Section 1. Emergency Purchases\n"
                        "Emergency purchases need Finance Controller approval "
                        "and a documented justification before release.\n"
                    ).encode("utf-8"),
                )
            session.expire_all()
            document = await session.get(PolicyDocument, document_id)
            assert document is not None
            assert document.status == "indexed"
            assert document.version == "2.0"
            assert document.sha256 == new_sha
            assert set((await session.scalars(
                select(PolicyChunk.id).where(PolicyChunk.document_id == document_id)
            )).all()) == new_chunk_ids
    finally:
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await admin_engine.dispose()
