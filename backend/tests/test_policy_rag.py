from datetime import datetime, timezone

import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy import select, type_coerce
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.policy import rag
from app.shared.database import Base
from app.shared.models import PolicyChunk, PolicyDocument


def test_policy_chunking_preserves_section_heading() -> None:
    text = "1. PO Variance\nInvoices exceeding the purchase order tolerance require review.\n\n2. Duplicate invoices\nDuplicate invoice numbers must be held."
    chunks = rag._chunk_text(text)
    assert len(chunks) >= 2
    assert any("PO Variance" in (section or "") for section, _ in chunks)
    assert all(body for _, body in chunks)


def test_policy_extraction_rejects_binary_text() -> None:
    with pytest.raises(rag.PolicyRAGError):
        rag._extract_text("policy.txt", b"\xff\xfe\xfa")


@pytest.mark.asyncio
async def test_policy_search_is_tenant_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]

    monkeypatch.setattr(rag, "_embed", fake_embed)
    async with factory() as session:
        now = datetime.now(timezone.utc)
        own = PolicyDocument(
            id="pdoc_own", tenant_id="tenant_a", title="AP Policy",
            original_filename="ap.txt", sha256="a" * 64, version="1.0",
            status="indexed", uploaded_by="admin@test.example", created_at=now,
        )
        other = PolicyDocument(
            id="pdoc_other", tenant_id="tenant_b", title="Other Policy",
            original_filename="other.txt", sha256="b" * 64, version="1.0",
            status="indexed", uploaded_by="other@test.example", created_at=now,
        )
        session.add_all([own, other])
        await session.flush()
        session.add_all([
            PolicyChunk(
                id="pch_own", tenant_id="tenant_a", document_id=own.id,
                chunk_index=0, section="1. PO variance",
                content="PO variance above threshold requires procurement review.",
                embedding=[1.0, 0.0, 0.0], created_at=now,
            ),
            PolicyChunk(
                id="pch_other", tenant_id="tenant_b", document_id=other.id,
                chunk_index=0, section="Secret",
                content="Tenant B confidential policy content.",
                embedding=[1.0, 0.0, 0.0], created_at=now,
            ),
        ])
        await session.commit()

        results = await rag.search_policy(
            session, tenant_id="tenant_a", query="PO variance", limit=5
        )
        assert len(results) == 1
        assert results[0]["title"] == "AP Policy"
        assert "Tenant B" not in results[0]["content"]
        assert results[0]["citation"].startswith("AP Policy v1.0")

    await engine.dispose()


def test_postgres_policy_embedding_distance_expression_uses_pgvector_operator() -> None:
    embedding = type_coerce(PolicyChunk.embedding, Vector(384))
    distance = embedding.cosine_distance([0.0] * 384)
    statement = select(distance).compile(dialect=postgresql.dialect())
    assert "<=>" in str(statement)
    assert "policy_chunks.embedding" in str(statement)
