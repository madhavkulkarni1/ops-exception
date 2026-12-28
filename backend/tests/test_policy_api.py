from collections.abc import AsyncGenerator
from decimal import Decimal
from pathlib import Path

import pytest
from auth_helpers import login_client, seed_user
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.main import create_app
from app.policy import rag
from app.policy.engine import compute_bank_fingerprint
from app.shared.database import Base, get_db_session
from app.shared.models import Invoice, PurchaseOrder, Vendor
from app.workflow.graph import build_invoice_workflow
from app.workflow.service import run_invoice_guardrails

PASSWORD = "ValidPassw0rd!123"
FIXTURE_POLICY = (Path(__file__).parent / "fixtures" / "ap_policy_test.txt").read_text(
    encoding="utf-8-sig"
)
SEVEN_PERCENT_QUERY = "What approval is required for a 7% PO variance?"
EXPECTED_EVIDENCE = "A variance greater than 5 percent and up to 10 percent requires Procurement Manager approval."


@pytest.fixture
def fake_embed(monkeypatch: pytest.MonkeyPatch):
    import hashlib
    import math
    import re

    from app.shared.config import settings

    def _fake(texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.0] * settings.policy_embedding_dimensions
            for token in re.findall(r"[a-z0-9]+", text.lower()):
                index = int(hashlib.sha256(token.encode()).hexdigest(), 16) % len(vector)
                vector[index] += 1.0
            norm = math.sqrt(sum(component * component for component in vector)) or 1.0
            vectors.append([component / norm for component in vector])
        return vectors

    monkeypatch.setattr(rag, "_embed_sync", _fake)
    return _fake


@pytest.fixture
async def policy_client(fake_embed) -> AsyncGenerator[AsyncClient, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    for email, tenant, role in (
        ("admin_a@test.example", "tenant_a", "admin"),
        ("admin_b@test.example", "tenant_b", "admin"),
        ("analyst_a@test.example", "tenant_a", "analyst"),
    ):
        await seed_user(session_factory, email=email, password=PASSWORD, role=role, tenant_id=tenant)
    app = create_app()

    async def override_session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_session

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac

    await engine.dispose()


async def _upload(client: AsyncClient, filename: str = "ap_policy_test.txt") -> dict:
    response = await client.post(
        "/v1/policies/documents",
        data={"title": "Apex Accounts Payable Policy", "version": "1.0"},
        files={"file": (filename, FIXTURE_POLICY.encode("utf-8"), "text/plain")},
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_policy_authentication_and_rbac(policy_client: AsyncClient) -> None:
    response = await policy_client.get("/v1/policies/documents")
    assert response.status_code == 401

    await login_client(policy_client, email="analyst_a@test.example", password=PASSWORD)
    denied = await policy_client.post(
        "/v1/policies/documents",
        data={"title": "Apex Accounts Payable Policy", "version": "1.0"},
        files={"file": ("ap_policy_test.txt", FIXTURE_POLICY.encode("utf-8"), "text/plain")},
    )
    assert denied.status_code == 403
    assert denied.json()["title"] == "Forbidden"


@pytest.mark.asyncio
async def test_policy_upload_list_and_search_serialization(policy_client: AsyncClient) -> None:
    await login_client(policy_client, email="admin_a@test.example", password=PASSWORD)

    empty_docs = await policy_client.get("/v1/policies/documents")
    assert empty_docs.status_code == 200
    assert empty_docs.json() == []

    empty_search = await policy_client.get("/v1/policies/search", params={"q": SEVEN_PERCENT_QUERY})
    assert empty_search.status_code == 200
    assert empty_search.json()["results"] == []

    uploaded = await _upload(policy_client)
    assert uploaded["id"].startswith("pdoc_")
    assert uploaded["title"] == "Apex Accounts Payable Policy"
    assert uploaded["filename"] == "ap_policy_test.txt"
    assert uploaded["status"] == "indexed"
    assert uploaded["extracted_chars"] == len(FIXTURE_POLICY.strip())
    assert uploaded["chunk_count"] >= 4
    assert uploaded["section_count"] == uploaded["chunk_count"]
    assert uploaded["embedding_model"] == "BAAI/bge-small-en-v1.5"
    assert uploaded["embedding_dimensions"] == 384

    docs = await policy_client.get("/v1/policies/documents")
    assert len(docs.json()) == 1
    assert docs.json()[0]["id"] == uploaded["id"]

    search = await policy_client.get(
        "/v1/policies/search", params={"q": SEVEN_PERCENT_QUERY, "limit": 5}
    )
    assert search.status_code == 200
    body = search.json()
    assert body["query"] == SEVEN_PERCENT_QUERY
    assert body["embedding_model"] == "BAAI/bge-small-en-v1.5"
    assert body["embedding_dimensions"] == 384
    assert body["results"]
    top = body["results"][0]
    assert top["document_id"] == uploaded["id"]
    assert top["title"] == "Apex Accounts Payable Policy"
    assert top["citation"].startswith("Apex Accounts Payable Policy v1.0")
    assert isinstance(top["similarity"], float)

    duplicate = await policy_client.post(
        "/v1/policies/documents",
        data={"title": "Apex Accounts Payable Policy", "version": "1.0"},
        files={"file": ("ap_policy_test.txt", FIXTURE_POLICY.encode("utf-8"), "text/plain")},
    )
    assert duplicate.status_code == 400
    assert "already been uploaded" in duplicate.json()["detail"]


@pytest.mark.asyncio
async def test_policy_ask_returns_grounded_abstention_when_no_documents_exist(
    policy_client: AsyncClient,
) -> None:
    await login_client(policy_client, email="admin_a@test.example", password=PASSWORD)

    response = await policy_client.post(
        "/v1/policies/ask",
        json={"question": "What approval is required for an invoice variance?"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "insufficient_evidence"
    assert body["insufficient_evidence"] is True
    assert body["citations"] == []
    assert "couldn't find indexed policy evidence" in body["answer"]


@pytest.mark.asyncio
async def test_policy_ask_returns_natural_language_answer_with_resolved_citation(
    policy_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await login_client(policy_client, email="admin_a@test.example", password=PASSWORD)
    uploaded = await _upload(policy_client)

    def fake_answer(question: str, evidence: list[dict]) -> dict:
        assert question == "What is the PO variance approval rule?"
        assert evidence
        return {
            "answer": "The policy requires procurement review (Accounts Payable Policy v1.0, page 1).",
            "citations": [{
                "evidence_id": "E1",
                "document_id": uploaded["id"],
                "chunk_id": evidence[0]["chunk_id"],
                "title": "Apex Accounts Payable Policy",
                "version": "1.0",
                "filename": "ap_policy_test.txt",
                "section": evidence[0]["section"],
                "page_numbers": evidence[0]["page_numbers"],
                "citation": evidence[0]["citation"],
            }],
            "insufficient_evidence": False,
            "status": "answered",
            "model": "test-model",
        }

    monkeypatch.setattr("app.policy.router.generate_policy_answer", fake_answer)
    response = await policy_client.post(
        "/v1/policies/ask",
        json={"question": "What is the PO variance approval rule?"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "answered"
    assert body["citations"][0]["document_id"] == uploaded["id"]
    assert body["citations"][0]["chunk_id"]


@pytest.mark.asyncio
async def test_policy_ask_is_available_to_policy_view_role(policy_client: AsyncClient) -> None:
    await login_client(policy_client, email="analyst_a@test.example", password=PASSWORD)

    response = await policy_client.post(
        "/v1/policies/ask",
        json={"question": "What is the invoice approval policy?"},
    )

    assert response.status_code == 200


@pytest.mark.asyncio
async def test_policy_invalid_file_returns_meaningful_error(policy_client: AsyncClient) -> None:
    await login_client(policy_client, email="admin_a@test.example", password=PASSWORD)
    bad_extension = await policy_client.post(
        "/v1/policies/documents",
        data={"title": "Apex Accounts Payable Policy", "version": "1.0"},
        files={"file": ("policy.exe", FIXTURE_POLICY.encode("utf-8"), "application/octet-stream")},
    )
    assert bad_extension.status_code == 400
    assert "Only PDF, TXT and Markdown" in bad_extension.json()["detail"]

    bad_text = await policy_client.post(
        "/v1/policies/documents",
        data={"title": "Apex Accounts Payable Policy", "version": "1.0"},
        files={"file": ("policy.txt", b"\xff\xfe\xfa" * 20, "text/plain")},
    )
    assert bad_text.status_code == 400
    assert "UTF-8" in bad_text.json()["detail"]


@pytest.mark.asyncio
async def test_policy_tenant_isolation_via_api(policy_client: AsyncClient) -> None:
    await login_client(policy_client, email="admin_a@test.example", password=PASSWORD)
    await _upload(policy_client)

    await login_client(policy_client, email="admin_b@test.example", password=PASSWORD)
    assert (await policy_client.get("/v1/policies/documents")).json() == []
    search = await policy_client.get("/v1/policies/search", params={"q": SEVEN_PERCENT_QUERY})
    assert search.status_code == 200
    assert search.json()["results"] == []


@pytest.mark.asyncio
async def test_workflow_includes_policy_evidence_without_weakening_controls() -> None:
    """A 7% PO variance invoice keeps HITL and attaches the retrieved policy rule."""

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    checkpointer = MemorySaver()

    async with session_factory() as session:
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

        vendor = Vendor(
            tenant_id="tenant_default",
            name="Northstar Supplies",
            bank_fingerprint=compute_bank_fingerprint("ACCT-SAME", "BANK01"),
            status="active",
        )
        session.add(vendor)
        await session.flush()
        po = PurchaseOrder(
            tenant_id="tenant_default",
            po_number="PO-7PCT",
            vendor_id=vendor.id,
            authorized_amount=Decimal("4000.00"),
            currency="USD",
            status="open",
        )
        invoice = Invoice(
            tenant_id="tenant_default",
            invoice_number="INV-7PCT",
            vendor_name="Northstar Supplies",
            po_number="PO-7PCT",
            amount=Decimal("4280.00"),
            currency="USD",
            payload_hash="hash_inv_7pct",
            status="ingested",
        )
        session.add_all([po, invoice])
        await session.commit()

        # No fake embeddings: real FastEmbed must retrieve the variance rule.
        paused = await run_invoice_guardrails(
            session,
            tenant_id="tenant_default",
            actor="admin@test.example",
            invoice_id=invoice.id,
            correlation_id="corr_7pct",
            bank_account="ACCT-SAME",
            routing_code="BANK01",
            checkpointer=checkpointer,
        )
        assert paused["requires_hitl"] is True
        assert paused["status"] == "pending_hitl"
        assert paused["reason_codes"] == ["amount_drift"]

        state = build_invoice_workflow(checkpointer=checkpointer, async_mode=False).get_state(
            {"configurable": {"thread_id": f"tenant_default:{invoice.id}"}}
        ).values
        assert "Apex Accounts Payable Policy v1.0" in state["investigation_summary"]
        assert "Procurement Manager approval" in state["investigation_summary"]
        assert any(EXPECTED_EVIDENCE in item["content"] for item in state["policy_evidence"])
        assert result.document.id == state["policy_evidence"][0]["document_id"]

    await engine.dispose()
