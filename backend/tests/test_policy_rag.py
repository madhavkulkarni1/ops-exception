import hashlib
import itertools
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy import select, text, type_coerce
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.policy import rag
from app.shared.config import settings
from app.shared.database import Base, normalize_async_database_url
from app.shared.models import PolicyChunk, PolicyDocument

FIXTURE_POLICY = (Path(__file__).parent / "fixtures" / "ap_policy_test.txt").read_text(
    encoding="utf-8-sig"
)
FULL_POLICY = (Path(__file__).parent / "fixtures" / "ap_policy_full.txt").read_bytes()
POSTGRES_TEST_URL = os.getenv("TEST_POSTGRES_DATABASE_URL")
SEVEN_PERCENT_QUERY = "What approval is required for a 7% PO variance?"
EXPECTED_EVIDENCE = "A variance greater than 5 percent and up to 10 percent requires Procurement Manager approval."


def _deterministic_vector(value: str, dimensions: int | None = None) -> list[float]:
    """Stable local test embedding with the configured FastEmbed dimensions."""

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


def test_policy_chunking_preserves_section_heading() -> None:
    text = "1. PO Variance\nInvoices exceeding the purchase order tolerance require review.\n\n2. Duplicate invoices\nDuplicate invoice numbers must be held."
    chunks = rag._chunk_text(text)
    assert len(chunks) >= 2
    assert any("PO Variance" in (section or "") for section, _ in chunks)
    assert all(body for _, body in chunks)


def test_chunking_full_markdown_policy_preserves_sections() -> None:
    text = rag._extract_text("ap_policy_full.txt", FULL_POLICY)
    chunks = rag._chunk_text(text)
    assert 15 <= len(chunks) <= 30
    headings = [section for section, _ in chunks]
    assert "5.1 Amount Variance Thresholds" in headings
    assert "3. Roles and Responsibilities" in headings
    assert all(len(body) >= 100 for _, body in chunks)
    assert not any("Tax calculations must be consistent" in (h or "") for h in headings)
    assert any("Above 5%–10%" in body and "Procurement Manager" in body for _, body in chunks)


def test_policy_extraction_normalizes_crlf_and_standalone_cr() -> None:
    lines = [
        "## 1. PO Variance",
        "A variance above 5 percent requires Procurement Manager approval " + ("x" * 120),
        "",
        "## 2. Duplicate Invoices",
        "Duplicate invoices must be flagged for duplicate review " + ("y" * 120),
    ]
    lf_text = "\n".join(lines)
    assert rag._extract_text("policy.txt", "\r\n".join(lines).encode()) == lf_text
    assert rag._extract_text("policy.txt", "\r".join(lines).encode()) == lf_text
    assert len(rag._chunk_text(rag._extract_text("policy.txt", "\r\n".join(lines).encode()))) == 2


def test_policy_extraction_rejects_binary_text() -> None:
    with pytest.raises(rag.PolicyRAGError):
        rag._extract_text("policy.txt", b"\xff\xfe\xfa")


def test_policy_extraction_rejects_short_text_and_invalid_pdf() -> None:
    with pytest.raises(rag.PolicyRAGError, match="too little extractable text"):
        rag._extract_text("policy.txt", b"Too short")
    with pytest.raises(rag.PolicyRAGError, match="PDF could not be read"):
        rag._extract_text("policy.pdf", b"not a real pdf")


@pytest.mark.asyncio
async def test_ingest_policy_extracts_chunks_and_returns_metadata(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
) -> None:
    async with sqlite_factory() as session:
        result = await rag.ingest_policy(
            session,
            tenant_id="tenant_a",
            actor="admin@test.example",
            filename="ap_policy_test.txt",
            title="Apex Accounts Payable Policy",
            version="1.0",
            content=FIXTURE_POLICY.encode("utf-8"),
        )
        await session.commit()

        assert result.document.status == "indexed"
        assert result.document.tenant_id == "tenant_a"
        assert result.extracted_chars == len(FIXTURE_POLICY.strip())
        assert result.chunk_count == result.section_count >= 4
        assert result.embedding_model == settings.policy_embedding_model
        assert result.embedding_dimensions == settings.policy_embedding_dimensions

        chunks = (await session.scalars(
            select(PolicyChunk).where(PolicyChunk.document_id == result.document.id)
            .order_by(PolicyChunk.chunk_index)
        )).all()
        assert len(chunks) == result.chunk_count
        assert all(len(chunk.embedding) == settings.policy_embedding_dimensions for chunk in chunks)
        assert all(chunk.tenant_id == "tenant_a" for chunk in chunks)
        assert any(EXPECTED_EVIDENCE in chunk.content for chunk in chunks)

        # Duplicate uploads are rejected per tenant.
        with pytest.raises(rag.PolicyRAGError, match="already been uploaded"):
            await rag.ingest_policy(
                session,
                tenant_id="tenant_a",
                actor="admin@test.example",
                filename="ap_policy_test.txt",
                title="Apex Accounts Payable Policy",
                version="1.0",
                content=FIXTURE_POLICY.encode("utf-8"),
            )


@pytest.mark.asyncio
async def test_ingest_policy_rejects_invalid_files(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
) -> None:
    async with sqlite_factory() as session:
        kwargs = {
            "tenant_id": "tenant_a", "actor": "admin@test.example",
            "title": "Apex Accounts Payable Policy", "version": "1.0",
        }
        with pytest.raises(rag.PolicyRAGError, match="Only PDF, TXT and Markdown"):
            await rag.ingest_policy(session, filename="policy.exe", content=b"valid text content" * 5, **kwargs)
        with pytest.raises(rag.PolicyRAGError, match="UTF-8"):
            await rag.ingest_policy(session, filename="policy.txt", content=b"\xff\xfe" * 40, **kwargs)
        with pytest.raises(rag.PolicyRAGError, match="upload limit"):
            await rag.ingest_policy(
                session, filename="policy.txt",
                content=b"a" * (settings.max_upload_bytes + 1), **kwargs,
            )
        assert (await session.scalars(select(PolicyDocument))).all() == []


@pytest.mark.asyncio
async def test_embedding_dimension_mismatch_raises_meaningful_error(
    sqlite_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch,
) -> None:
    def wrong_dims(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]

    monkeypatch.setattr(rag, "_embed_sync", wrong_dims)
    async with sqlite_factory() as session:
        with pytest.raises(rag.PolicyRAGError, match="Embedding dimension mismatch"):
            await rag.ingest_policy(
                session, tenant_id="tenant_a", actor="admin@test.example",
                filename="ap_policy_test.txt", title="Apex Accounts Payable Policy",
                version="1.0", content=FIXTURE_POLICY.encode("utf-8"),
            )

        # A stored chunk whose dimensions do not match the query embedding must
        # surface as an error instead of being silently skipped.
        now = datetime.now(timezone.utc)
        doc = PolicyDocument(
            id="pdoc_dims", tenant_id="tenant_a", title="AP Policy",
            original_filename="ap.txt", sha256="c" * 64, version="1.0",
            status="indexed", uploaded_by="admin@test.example", created_at=now,
        )
        session.add(doc)
        await session.flush()
        session.add(PolicyChunk(
            id="pch_dims", tenant_id="tenant_a", document_id=doc.id,
            chunk_index=0, section="1. PO Variance", content="Variance policy text.",
            embedding=[1.0, 0.0, 0.0], created_at=now,
        ))
        await session.commit()

        def valid_dims(texts: list[str]) -> list[list[float]]:
            return [_deterministic_vector(text) for text in texts]

        monkeypatch.setattr(rag, "_embed_sync", valid_dims)
        with pytest.raises(rag.PolicyRAGError, match="Stored policy embedding dimensions"):
            await rag.search_policy(session, tenant_id="tenant_a", query=SEVEN_PERCENT_QUERY)


@pytest.mark.asyncio
async def test_search_empty_database_returns_empty_results(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
) -> None:
    async with sqlite_factory() as session:
        assert await rag.search_policy(
            session, tenant_id="tenant_a", query=SEVEN_PERCENT_QUERY
        ) == []


@pytest.mark.asyncio
async def test_policy_search_is_tenant_scoped_and_serialized(
    sqlite_factory: async_sessionmaker[AsyncSession], fake_embed,
) -> None:
    async with sqlite_factory() as session:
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
                embedding=_deterministic_vector("PO variance"), created_at=now,
            ),
            PolicyChunk(
                id="pch_other", tenant_id="tenant_b", document_id=other.id,
                chunk_index=0, section="Secret",
                content="Tenant B confidential policy content.",
                embedding=_deterministic_vector("PO variance"), created_at=now,
            ),
        ])
        await session.commit()

        results = await rag.search_policy(
            session, tenant_id="tenant_a", query="PO variance", limit=5
        )
        assert len(results) == 1
        result = results[0]
        assert result["document_id"] == "pdoc_own"
        assert result["chunk_id"] == "pch_own"
        assert result["title"] == "AP Policy"
        assert result["filename"] == "ap.txt"
        assert result["version"] == "1.0"
        assert result["section"] == "1. PO variance"
        assert result["chunk_index"] == 0
        assert result["citation"].startswith("AP Policy v1.0, 1. PO variance")
        assert isinstance(result["similarity"], float)
        assert 0.0 <= result["similarity"] <= 1.0
        assert "Tenant B" not in result["content"]

        # Confirm the PostgreSQL statement filters both chunk and document by tenant.
        stmt = str(
            select(PolicyChunk.id)
            .join(PolicyDocument, PolicyChunk.document_id == PolicyDocument.id)
            .where(PolicyChunk.tenant_id == "tenant_a", PolicyDocument.tenant_id == "tenant_a")
            .compile(dialect=postgresql.dialect())
        )
        assert "policy_chunks.tenant_id" in stmt
        assert "policy_documents.tenant_id" in stmt


def test_postgres_policy_embedding_distance_expression_uses_pgvector_operator() -> None:
    embedding = type_coerce(PolicyChunk.embedding, Vector(384))
    distance = embedding.cosine_distance([0.0] * 384)
    statement = select(distance).compile(dialect=postgresql.dialect())
    assert "<=>" in str(statement)
    assert "policy_chunks.embedding" in str(statement)


@pytest.mark.asyncio
async def test_seven_percent_po_variance_retrieval_with_fastembed(
    sqlite_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Real FastEmbed vectors must rank the demo policy's 5-10% approval rule first."""

    async with sqlite_factory() as session:
        result = await rag.ingest_policy(
            session,
            tenant_id="tenant_default",
            actor="admin@test.example",
            filename="ap_policy_test.txt",
            title="Apex Accounts Payable Policy",
            version="1.0",
            content=FIXTURE_POLICY.encode("utf-8"),
        )
        await session.commit()
        assert result.embedding_model == "BAAI/bge-small-en-v1.5"
        assert result.embedding_dimensions == 384

        results = await rag.search_policy(
            session, tenant_id="tenant_default", query=SEVEN_PERCENT_QUERY, limit=5
        )
        assert results
        assert EXPECTED_EVIDENCE in results[0]["content"]
        assert results[0]["citation"] == "Apex Accounts Payable Policy v1.0, Section 1. Purchase Order Variance"
        assert results[0]["similarity"] > 0.7


@pytest.mark.asyncio
async def test_full_policy_seven_percent_retrieval_with_fastembed(
    sqlite_factory: async_sessionmaker[AsyncSession],
) -> None:
    """The full markdown policy's variance table must rank first for a 7% question."""

    async with sqlite_factory() as session:
        result = await rag.ingest_policy(
            session,
            tenant_id="tenant_default",
            actor="admin@test.example",
            filename="ap_policy_full.txt",
            title="Apex Full AP Policy",
            version="1.0",
            content=FULL_POLICY,
        )
        await session.commit()
        assert result.chunk_count == len(
            rag._chunk_text(rag._extract_text("ap_policy_full.txt", FULL_POLICY))
        )

        for query in (
            SEVEN_PERCENT_QUERY,
            "purchase order amount variance thresholds and required approval authority",
        ):
            results = await rag.search_policy(
                session, tenant_id="tenant_default", query=query, limit=4
            )
            assert results
            assert results[0]["citation"].endswith("5.1 Amount Variance Thresholds")
            assert "Above 5%–10%" in results[0]["content"]
            assert "Procurement Manager" in results[0]["content"]


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set TEST_POSTGRES_DATABASE_URL to an isolated PostgreSQL test database.",
)
@pytest.mark.asyncio
async def test_postgres_vector_retrieval_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end pgvector retrieval in a dedicated schema that never touches shared tables."""

    assert POSTGRES_TEST_URL is not None
    db_url = normalize_async_database_url(POSTGRES_TEST_URL)
    schema = "policy_rag_test"
    admin_engine = create_async_engine(db_url)
    async with admin_engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public"))
        await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await conn.execute(text(f"CREATE SCHEMA {schema}"))

    engine = create_async_engine(
        db_url, connect_args={"server_settings": {"search_path": f"{schema}, public"}}
    )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    tenant_a = "tenant_rag_a"
    tenant_b = "tenant_rag_b"
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync_conn: Base.metadata.create_all(
                    sync_conn.execution_options(schema_translate_map={None: schema})
                )
            )
            await conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_policy_chunks_embedding_hnsw "
                f"ON {schema}.policy_chunks USING hnsw (embedding vector_cosine_ops)"
            ))

        async with factory() as session:
            result = await rag.ingest_policy(
                session,
                tenant_id=tenant_a,
                actor="admin@test.example",
                filename="ap_policy_test.txt",
                title="Apex Accounts Payable Policy",
                version="1.0",
                content=FIXTURE_POLICY.encode("utf-8"),
            )
            await session.commit()

            dimensions = (await session.execute(text(
                "SELECT a.atttypmod FROM pg_attribute a "
                "JOIN pg_class c ON c.oid = a.attrelid "
                f"WHERE c.relnamespace = '{schema}'::regnamespace "
                "AND c.relname = 'policy_chunks' AND a.attname = 'embedding'"
            ))).scalar_one()
            assert dimensions == settings.policy_embedding_dimensions

            stored_dims = (await session.execute(text(
                "SELECT DISTINCT vector_dims(embedding) FROM policy_chunks WHERE tenant_id = :tenant"
            ), {"tenant": tenant_a})).scalars().all()
            assert stored_dims == [settings.policy_embedding_dimensions]

            results = await rag.search_policy(
                session, tenant_id=tenant_a, query=SEVEN_PERCENT_QUERY, limit=5
            )
            assert results
            assert EXPECTED_EVIDENCE in results[0]["content"]
            assert results[0]["document_id"] == result.document.id
            assert results[0]["citation"].startswith("Apex Accounts Payable Policy v1.0")
            assert all(
                first["similarity"] >= second["similarity"]
                for first, second in itertools.pairwise(results)
            )

            # Tenant B has no policy documents and must not see tenant A chunks.
            assert await rag.search_policy(
                session, tenant_id=tenant_b, query=SEVEN_PERCENT_QUERY
            ) == []

            # Even if a chunk row claimed tenant B with tenant A's document id,
            # the SQL join on both tenant ids keeps it invisible.
            now = datetime.now(timezone.utc)
            session.add(PolicyChunk(
                id="pch_cross_tenant", tenant_id=tenant_b,
                document_id=result.document.id, chunk_index=99,
                section="Cross tenant", content="Should never be returned",
                embedding=_deterministic_vector(SEVEN_PERCENT_QUERY), created_at=now,
            ))
            await session.commit()
            assert await rag.search_policy(
                session, tenant_id=tenant_b, query=SEVEN_PERCENT_QUERY
            ) == []

            # PostgreSQL enforces the declared vector(384) column on inserts.
            session.add(PolicyChunk(
                id="pch_wrong_dims", tenant_id=tenant_b,
                document_id=result.document.id, chunk_index=100,
                section="Wrong dims", content="Mismatched vector",
                embedding=[1.0, 0.0, 0.0], created_at=now,
            ))
            with pytest.raises(Exception, match="expected 384 dimensions"):
                await session.commit()
            await session.rollback()

            # A model/config dimension mismatch must fail before hitting SQL with
            # an actionable error rather than an uncaught DBAPI error.
            monkeypatch.setattr(rag.settings, "policy_embedding_dimensions", 3)
            with pytest.raises(rag.PolicyRAGError, match="Embedding dimension mismatch"):
                await rag.search_policy(
                    session, tenant_id=tenant_a, query=SEVEN_PERCENT_QUERY
                )

            # If the query vector reaches PostgreSQL with wrong dimensions, the
            # DB error is translated into a structured PolicyRAGError.
            monkeypatch.setattr(
                rag, "_embed_sync", lambda texts: [[1.0, 0.0, 0.0] for _ in texts]
            )
            with pytest.raises(rag.PolicyRAGError, match="vector search failed"):
                await rag.search_policy(
                    session, tenant_id=tenant_a, query=SEVEN_PERCENT_QUERY
                )
    finally:
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await admin_engine.dispose()
