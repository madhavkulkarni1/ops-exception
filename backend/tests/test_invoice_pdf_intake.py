"""End-to-end tests for PDF invoice intake, OCR, PO creation and Ollama RAG."""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import ClassVar

import httpx
import pypdfium2 as pdfium
import pytest
from auth_helpers import login_client, seed_user
from httpx import ASGITransport, AsyncClient
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from typing_extensions import Self

from app.b2b.business_rag import (
    business_rag_query,
    search_business_chunks,
)
from app.b2b.seeds import seed_b2b_reference_data
from app.main import create_app
from app.shared.config import settings
from app.shared.database import Base, get_db_session
from app.shared.models import (
    BusinessRAGChunk768,
)
from app.shared.ollama import (
    EmbeddingDimensionError,
    OllamaClientError,
    chat_completion,
    embed_texts,
    validate_embeddings,
)

PASSWORD = "ValidPassw0rd!123"
TENANT = "tenant_intake"
OTHER_TENANT = "tenant_intake_other"
VENDOR_CODE = "V001"
VENDOR_GSTIN = "27AACCA1234A1Z5"
BUYER_GSTIN = "27AADCN5678B1Z2"


def _invoice_pdf(
    *,
    supplier_invoice_number: str = "INV-2026-100",
    po_number: str = "PO-INTAKE-1",
    subtotal: str = "2000.00",
    tax_amount: str = "360.00",
    total: str = "2360.00",
    include_header: bool = True,
) -> bytes:
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=A4)
    lines = []
    if include_header:
        lines = [
            "SUPPLIER: Acme Components Pvt Ltd",
            f"SUPPLIER GSTIN: {VENDOR_GSTIN}",
            "BILL TO: Northstar Industries",
            f"BUYER GSTIN: {BUYER_GSTIN}",
            f"Invoice No: {supplier_invoice_number}",
            "Invoice Date: 2026-03-15",
            "Due Date: 2026-04-15",
            f"PO Number: {po_number}",
            "Currency: INR",
        ]
    lines.extend(
        [
            "Description | Qty | Rate | Tax % | Amount | Total",
            "Bearing 6204 | 10 | 100.00 | 18 | 1000.00 | 1180.00",
            "Oil Seal | 5 | 200.00 | 18 | 1000.00 | 1180.00",
            f"Subtotal: {subtotal}",
            f"Total Tax: {tax_amount}",
            f"Grand Total: {total}",
        ]
    )
    y = 800
    for line in lines:
        pdf.drawString(40, y, line)
        y -= 20
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def _scanned_pdf(source_pdf: bytes) -> bytes:
    doc = pdfium.PdfDocument(source_pdf)
    image = doc[0].render(scale=200 / 72).to_pil().convert("RGB")
    buf = io.BytesIO()
    image.save(buf, format="PDF", resolution=200)
    return buf.getvalue()


@pytest.fixture
async def intake_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[AsyncClient, None]:
    monkeypatch.setattr(settings, "document_storage_dir", (tmp_path / "documents").resolve())
    monkeypatch.setattr(settings, "invoice_llm_fallback_enabled", False)
    monkeypatch.setattr(settings, "ollama_embed_base_url", "http://127.0.0.1:11434")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'intake.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_b2b_reference_data(session, tenant_id=TENANT)
    for tenant in (TENANT, OTHER_TENANT):
        for role in ("admin", "analyst"):
            await seed_user(
                factory,
                email=f"{role}.{tenant}@example.test",
                password=PASSWORD,
                role=role,
                tenant_id=tenant,
            )
    app = create_app()
    app.state.session_factory = factory

    async def override_session() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    await engine.dispose()


async def _login(client: AsyncClient, tenant: str = TENANT) -> None:
    await login_client(
        client, email=f"admin.{tenant}@example.test", password=PASSWORD, tenant_id=tenant
    )


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self) -> dict:
        return self._payload


class _FakeAsyncClient:
    """Stub httpx.AsyncClient for deterministic Ollama provider tests."""

    calls: ClassVar[list[dict]] = []
    dims: ClassVar[int] = 768
    model: ClassVar[str] = "nomic-embed-text:latest"
    status_code: ClassVar[int] = 200
    error_payload: ClassVar[dict | None] = None
    chat_answer: ClassVar[str] = "2360.00 INR"
    raise_error: ClassVar[Exception | None] = None

    def __init__(self, *, timeout: float | None = None) -> None:
        self.timeout = timeout

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def post(self, url: str, json: dict, headers: dict) -> _FakeResponse:
        cls = self.__class__
        cls.calls.append({"url": url, "json": json, "headers": headers})
        if cls.raise_error is not None:
            raise cls.raise_error
        if cls.error_payload is not None:
            return _FakeResponse(cls.error_payload, cls.status_code)
        if url.endswith("/api/embed"):
            inputs = json.get("input", [])
            if isinstance(inputs, str):
                inputs = [inputs]
            return _FakeResponse(
                {"model": cls.model, "embeddings": _fake_vectors(len(inputs), cls.dims)}
            )
        if url.endswith("/v1/chat/completions"):
            return _FakeResponse(
                {"choices": [{"message": {"content": cls.chat_answer}}]}
            )
        return _FakeResponse({"error": "unexpected endpoint"}, status_code=404)


def _fake_vectors(count: int, dims: int = 768) -> list[list[float]]:
    return [[1.0] + [0.0] * (dims - 1) for _ in range(count)]


@pytest.fixture
def fake_ollama(monkeypatch: pytest.MonkeyPatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.dims = 768
    _FakeAsyncClient.model = "nomic-embed-text:latest"
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.error_payload = None
    _FakeAsyncClient.chat_answer = "2360.00 INR"
    _FakeAsyncClient.raise_error = None
    monkeypatch.setattr("app.shared.ollama.httpx.AsyncClient", _FakeAsyncClient)
    return _FakeAsyncClient


async def test_digital_pdf_upload_review_commit_and_persistence(
    intake_client: AsyncClient, tmp_path: Path, fake_ollama
) -> None:
    fake_ollama.dims = 768
    await _login(intake_client)
    po_resp = await intake_client.post(
        "/v1/b2b/purchase-orders",
        json={
            "po_number": "PO-INTAKE-1",
            "vendor": {"entity_code": VENDOR_CODE},
            "currency": "INR",
            "lines": [{"sku": "SKU-001", "ordered_qty": "10", "unit_price": "100.00"}],
        },
    )
    assert po_resp.status_code == 201, po_resp.text

    pdf = _invoice_pdf()
    upload = await intake_client.post(
        "/v1/b2b/invoice-uploads",
        files={"file": ("supplier.pdf", pdf, "application/pdf")},
    )
    assert upload.status_code == 201, upload.text
    draft = upload.json()
    replay = await intake_client.post(
        "/v1/b2b/invoice-uploads",
        files={"file": ("renamed-supplier-copy.pdf", pdf, "application/pdf")},
    )
    assert replay.status_code == 201, replay.text
    assert replay.json()["draft_id"] == draft["draft_id"]
    assert draft["extraction_mode"] == "digital"
    assert draft["provider"] == "deterministic"
    assert draft["validation_errors"] == []
    assert draft["fields"]["supplier_invoice_number"]["value"] == "INV-2026-100"
    assert draft["fields"]["supplier_invoice_number"]["confidence"] == 0.95
    assert draft["fields"]["supplier_invoice_number"]["page_refs"] == [1]
    assert draft["fields"]["supplier_gstin"]["value"] == VENDOR_GSTIN
    assert draft["fields"]["total"]["value"] == "2360.00"
    assert len(draft["lines"]) == 2
    assert draft["lines"][0]["quantity"]["value"] == "10.000"
    assert draft["lines"][0]["tax_amount"]["value"] == "180.00"

    draft_id = draft["draft_id"]
    fetched = await intake_client.get(f"/v1/b2b/invoice-uploads/{draft_id}")
    assert fetched.status_code == 200
    assert fetched.json()["fields"]["total"]["value"] == "2360.00"

    # Editable review: manually override buyer name with confidence provenance.
    review = await intake_client.patch(
        f"/v1/b2b/invoice-uploads/{draft_id}",
        json={"fields": {"buyer_name": {"value": "Northstar Industries Ltd", "method": "manual"}}},
    )
    assert review.status_code == 200
    assert review.json()["fields"]["buyer_name"]["confidence"] == 1.0

    commit = await intake_client.post(f"/v1/b2b/invoice-uploads/{draft_id}/commit")
    assert commit.status_code == 200, commit.text
    result = commit.json()
    assert result["validation_status"] == "valid"
    assert result["amount"] == "2360.00"
    assert result["po_number"] == "PO-INTAKE-1"
    assert result["rag_indexed"] is True

    invoice_id = result["invoice_id"]
    detail = (await intake_client.get(f"/v1/b2b/supplier-invoices/{invoice_id}")).json()
    assert detail["buyer_name"] == "Northstar Industries Ltd"
    assert detail["supplier_gstin"] == VENDOR_GSTIN
    assert detail["document"]["sha256"] == hashlib.sha256(pdf).hexdigest()
    assert detail["document"]["original_pdf_preserved"] is True
    assert len(detail["lines"]) == 2
    assert detail["lines"][0]["page_refs"] == [1]
    stored = (
        settings.document_storage_dir / TENANT / f"{hashlib.sha256(pdf).hexdigest()}.pdf"
    )
    assert stored.read_bytes() == pdf

    assert any(call["url"].endswith("/api/embed") for call in fake_ollama.calls)
    assert all(
        call["headers"].get("Authorization") is None for call in fake_ollama.calls
    )


async def test_invoice_upload_enforces_configured_size_limit(
    intake_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _login(intake_client)
    monkeypatch.setattr(settings, "max_upload_bytes", 32)
    upload = await intake_client.post(
        "/v1/b2b/invoice-uploads",
        files={"file": ("oversized.pdf", b"%PDF-" + b"x" * 40, "application/pdf")},
    )
    assert upload.status_code == 400
    assert "too large" in upload.json()["detail"].lower()


async def test_scanned_pdf_uses_ocr(intake_client: AsyncClient, fake_ollama) -> None:
    await _login(intake_client)
    scanned = _scanned_pdf(_invoice_pdf(supplier_invoice_number="INV-SCAN-77"))
    upload = await intake_client.post(
        "/v1/b2b/invoice-uploads",
        files={"file": ("scanned.pdf", scanned, "application/pdf")},
    )
    assert upload.status_code == 201, upload.text
    draft = upload.json()
    assert draft["extraction_mode"] == "ocr"
    assert "ocr_applied:scanned_or_low_text_pages" in draft["warnings"]
    assert draft["fields"]["supplier_invoice_number"]["value"] == "INV-SCAN-77"
    assert draft["fields"]["total"]["value"] == "2360.00"
    assert draft["validation_errors"] == []
    assert draft["overall_confidence"] > 0.8


async def test_missing_fields_are_not_invented_and_commit_is_rejected(
    intake_client: AsyncClient, fake_ollama
) -> None:
    await _login(intake_client)
    pdf = _invoice_pdf(include_header=False)
    upload = await intake_client.post(
        "/v1/b2b/invoice-uploads",
        files={"file": ("sparse.pdf", pdf, "application/pdf")},
    )
    assert upload.status_code == 201
    draft = upload.json()
    assert draft["fields"]["supplier_invoice_number"]["value"] is None
    assert draft["fields"]["invoice_date"]["value"] is None
    assert draft["fields"]["supplier_name"]["value"] is None
    assert draft["fields"]["currency"]["value"] is None
    assert "missing_field:supplier_invoice_number" in draft["validation_errors"]
    assert "missing_field:supplier_name" in draft["validation_errors"]

    commit = await intake_client.post(f"/v1/b2b/invoice-uploads/{draft['draft_id']}/commit")
    assert commit.status_code == 200
    assert commit.json()["status"] == "rejected"
    assert commit.json()["validation_status"] == "invalid"
    assert commit.json()["rag_indexed"] is False


async def test_arithmetic_and_total_validation(intake_client: AsyncClient, fake_ollama) -> None:
    await _login(intake_client)
    bad_pdf = _invoice_pdf(subtotal="9999.00", tax_amount="1.00", total="1.00")
    upload = await intake_client.post(
        "/v1/b2b/invoice-uploads",
        files={"file": ("bad_math.pdf", bad_pdf, "application/pdf")},
    )
    errors = upload.json()["validation_errors"]
    assert "subtotal_mismatch" in errors
    assert "tax_mismatch" in errors
    assert "total_mismatch" in errors


async def test_duplicate_detection_and_tenant_isolation(
    intake_client: AsyncClient, fake_ollama
) -> None:
    fake_ollama.dims = 768
    pdf = _invoice_pdf(supplier_invoice_number="INV-DUP-1")
    await _login(intake_client, TENANT)
    first = await intake_client.post(
        "/v1/b2b/invoice-uploads", files={"file": ("one.pdf", pdf, "application/pdf")}
    )
    assert first.status_code == 201
    first_commit = await intake_client.post(
        f"/v1/b2b/invoice-uploads/{first.json()['draft_id']}/commit"
    )
    assert first_commit.status_code == 200

    # A punctuation/spacing variant has a different PDF hash and invoice number
    # string, but must still resolve to the same supplier identity.
    variant_pdf = _invoice_pdf(supplier_invoice_number="INV DUP 1")
    second = await intake_client.post(
        "/v1/b2b/invoice-uploads",
        files={"file": ("two.pdf", variant_pdf, "application/pdf")},
    )
    assert second.status_code == 201
    assert second.json()["duplicate_of_invoice_id"] == first_commit.json()["invoice_id"]
    assert any("duplicate_normalized_identifier" in w for w in second.json()["warnings"])

    # Cross-tenant isolation: same hash and supplier number in another tenant is independent.
    intake_client.headers.pop("X-CSRF-Token", None)
    intake_client.cookies.clear()
    await _login(intake_client, OTHER_TENANT)
    other = await intake_client.post(
        "/v1/b2b/invoice-uploads", files={"file": ("three.pdf", pdf, "application/pdf")}
    )
    assert other.status_code == 201
    assert other.json()["duplicate_of_invoice_id"] is None
    other_get = await intake_client.get(f"/v1/b2b/invoice-uploads/{first.json()['draft_id']}")
    assert other_get.status_code == 404


async def test_manual_po_draft_line_totals_and_status_lifecycle(
    intake_client: AsyncClient, fake_ollama
) -> None:
    fake_ollama.dims = 768
    await _login(intake_client)
    resp = await intake_client.post(
        "/v1/b2b/purchase-orders",
        json={
            "po_number": "PO-DRAFT-1",
            "vendor": {"entity_code": VENDOR_CODE},
            "currency": "USD",
            "status": "draft",
            "lines": [
                {
                    "item_code": "BRG-6204",
                    "description": "Deep groove ball bearing",
                    "ordered_qty": "2",
                    "unit_price": "125.50",
                    "tax_rate": "18",
                    "delivery_date": "2026-05-01T00:00:00Z",
                },
                {
                    "sku": "SKU-001",
                    "ordered_qty": "3",
                    "unit_price": "10.00",
                    "tax_rate": "0",
                },
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    po = resp.json()
    assert po["status"] == "draft"
    assert po["subtotal"] == "281.00"
    assert po["tax_amount"] == "45.18"
    assert po["total_amount"] == "326.18"
    assert po["authorized_amount"] == "326.18"
    assert len(po["lines"]) == 2

    opened = await intake_client.post(
        f"/v1/b2b/purchase-orders/{po['id']}/status", json={"status": "open"}
    )
    assert opened.status_code == 200
    assert opened.json()["status"] == "open"
    detail = (await intake_client.get(f"/v1/b2b/purchase-orders/{po['id']}")).json()
    assert detail["status"] == "open"
    assert detail["lines"][0]["delivery_date"].startswith("2026-05-01")


async def test_ollama_embed_batch_dimensions_auth_and_provider_failures(
    fake_ollama, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ollama_embed_token", None)
    vectors = await embed_texts(["alpha", "beta"])
    assert len(vectors) == 2
    assert len(vectors[0]) == 768
    assert fake_ollama.calls[-1]["url"] == "http://127.0.0.1:11434/api/embed"
    assert fake_ollama.calls[-1]["json"]["model"] == "nomic-embed-text:latest"
    assert fake_ollama.calls[-1]["json"]["input"] == ["alpha", "beta"]

    # Auth header is sent when configured, but never appears in error text.
    monkeypatch.setattr(settings, "ollama_embed_token", "super-secret-token")
    try:
        fake_ollama.error_payload = {"error": "boom"}
        fake_ollama.status_code = 401
        with pytest.raises(OllamaClientError) as err:
            await embed_texts(["alpha"])
        assert "super-secret-token" not in str(err.value)
        assert fake_ollama.calls[-1]["headers"]["Authorization"] == "Bearer super-secret-token"
        fake_ollama.error_payload = None
        fake_ollama.status_code = 200
    finally:
        monkeypatch.setattr(settings, "ollama_embed_token", None)

    # Wrong dimension is rejected so HNSW indexes never mix models/dimensions.
    fake_ollama.dims = 1536
    with pytest.raises(EmbeddingDimensionError):
        await embed_texts(["alpha"])
    fake_ollama.dims = 768

    # Wrong model returned is rejected.
    fake_ollama.model = "other-model"
    with pytest.raises(OllamaClientError, match="model mismatch"):
        await embed_texts(["alpha"])
    fake_ollama.model = "nomic-embed-text:latest"

    # Provider timeout is surfaced cleanly.
    fake_ollama.raise_error = httpx.TimeoutException("timed out")
    with pytest.raises(OllamaClientError, match="unavailable or timed out"):
        await embed_texts(["alpha"])
    fake_ollama.raise_error = None

    monkeypatch.setattr(settings, "ollama_chat_token", "chat-secret")
    fake_ollama.chat_answer = "grounded answer"
    answer = await chat_completion([{"role": "user", "content": "hi"}])
    assert answer == "grounded answer"
    assert fake_ollama.calls[-1]["headers"]["Authorization"] == "Bearer chat-secret"
    monkeypatch.setattr(settings, "ollama_chat_token", None)


async def test_validate_embeddings_strictness() -> None:
    validate_embeddings([[0.1, 0.2]], expected_count=1, expected_dimensions=2)
    with pytest.raises(EmbeddingDimensionError):
        validate_embeddings([[0.1]], expected_count=1, expected_dimensions=2)
    with pytest.raises(OllamaClientError):
        validate_embeddings([[float("nan"), 0.2]], expected_count=1, expected_dimensions=2)
    with pytest.raises(OllamaClientError):
        validate_embeddings([[0.1, 0.2]], expected_count=2, expected_dimensions=2)


async def test_business_rag_tenant_scope_and_sql_facts(
    intake_client: AsyncClient, fake_ollama
) -> None:
    await _login(intake_client)
    po = await intake_client.post(
        "/v1/b2b/purchase-orders",
        json={
            "po_number": "PO-RAG-1",
            "vendor": {"entity_code": VENDOR_CODE},
            "lines": [{"sku": "SKU-001", "ordered_qty": "4", "unit_price": "50.00"}],
        },
    )
    assert po.status_code == 201
    upload = await intake_client.post(
        "/v1/b2b/invoice-uploads",
        files={"file": ("rag.pdf", _invoice_pdf(po_number="PO-RAG-1"), "application/pdf")},
    )
    commit = await intake_client.post(
        f"/v1/b2b/invoice-uploads/{upload.json()['draft_id']}/commit"
    )
    assert commit.status_code == 200

    async with _session_for_test(intake_client)() as session:
        chunks = await search_business_chunks(
            session, tenant_id=TENANT, question="invoice total"
        )
        assert chunks
        invoice_chunks = await search_business_chunks(
            session, tenant_id=TENANT, question="invoice total", entity_type="invoice"
        )
        po_chunks = await search_business_chunks(
            session, tenant_id=TENANT, question="purchase order", entity_type="purchase_order"
        )
        assert invoice_chunks and all(row["entity_type"] == "invoice" for row in invoice_chunks)
        assert po_chunks and all(row["entity_type"] == "purchase_order" for row in po_chunks)
        assert all(chunk["embedding_model"] == "nomic-embed-text:latest" for chunk in chunks)
        assert all(chunk["similarity"] >= 0.99 for chunk in chunks)

        rows = (await session.scalars(select(BusinessRAGChunk768))).all()
        assert rows and all(row.tenant_id == TENANT for row in rows)
        answer = await business_rag_query(
            session, tenant_id=TENANT, question="What is the invoice total?"
        )
        assert answer["structured_facts"]["invoices"][0]["amount"] == "2360.00"
        assert answer["structured_facts"]["purchase_orders"][0]["status"] == "open"
        assert answer["answer"] == "2360.00 INR"
        assert any(call["url"].endswith("/v1/chat/completions") for call in fake_ollama.calls)

    filtered = await intake_client.post(
        "/v1/b2b/rag/query",
        json={"question": "show purchase orders", "entity_type": "purchase_order"},
    )
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["chunks"]
    assert all(
        chunk["entity_type"] == "purchase_order"
        for chunk in filtered.json()["chunks"]
    )


def _session_for_test(client: AsyncClient):
    return client._transport.app.state.session_factory  # type: ignore[attr-defined]


def test_pgvector_dimensions_and_hnsw_compatibility() -> None:
    from sqlalchemy.dialects import postgresql, sqlite

    policy_col = Base.metadata.tables["policy_chunks"].c.embedding
    business_col = Base.metadata.tables["business_rag_chunks_768"].c.embedding
    assert policy_col.type.dialect_impl(postgresql.dialect()).dim == 384
    assert business_col.type.dialect_impl(postgresql.dialect()).dim == 768
    assert isinstance(policy_col.type.dialect_impl(sqlite.dialect()), __import__("sqlalchemy").JSON)
    assert isinstance(business_col.type.dialect_impl(sqlite.dialect()), __import__("sqlalchemy").JSON)

    migration = Path(__file__).resolve().parents[1] / "alembic/versions/0007_invoice_ocr_rag.py"
    source = migration.read_text(encoding="utf-8")
    assert 'postgresql_using="hnsw"' in source
    assert 'postgresql_ops={"embedding": "vector_cosine_ops"}' in source
    assert "Vector(768) if dialect == \"postgresql\"" in source
    assert "batch_alter_table" in source
