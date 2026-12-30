"""Stage 3: typed AI investigation exposure through the authenticated exception API."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from decimal import Decimal

import pytest
from auth_helpers import login_client, seed_user
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.base import CheckpointTuple
from langgraph.checkpoint.memory import MemorySaver
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.main import create_app
from app.shared.database import Base, get_db_session
from app.shared.models import Invoice, PurchaseOrder, Vendor
from app.workflow import exceptions as exceptions_module
from app.workflow import service as workflow_service
from app.workflow.schemas import AIInvestigationResult, ExceptionDetailResponse
from app.workflow.service import run_invoice_guardrails

PASSWORD = "ValidPassw0rd!123"
POLICY_HIT = {
    "citation": "Apex Accounts Payable Policy v1.0, 5.1 Amount Variance Thresholds",
    "document_id": "pdoc_policy_1",
    "chunk_id": "pch_policy_1",
    "section": "5.1 Amount Variance Thresholds",
    "content": "Above 5%–10% | Procurement Manager approval required",
    "similarity": 0.82,
}


class FakeSearch:
    def __init__(self, hits):
        self.hits = hits

    async def __call__(self, session, *, tenant_id, query, limit=5):
        return self.hits[:limit]


class ContradictoryModel:
    """Model prose that contradicts deterministic policy §5.1 while staying safe."""

    def __init__(self, invoice_id: str):
        self.invoice_id = invoice_id

    def investigate(self, request) -> str:
        return json.dumps(
            {
                "exception_summary": "Only routine AP review is needed; no Procurement Manager sign-off.",
                "evidence": [
                    {
                        "source_type": "invoice",
                        "source_id": self.invoice_id,
                        "detail": "Invoice 4280.00 USD vs PO 4000.00 USD",
                    }
                ],
                "policy_citations": [
                    {
                        "citation": POLICY_HIT["citation"],
                        "section": POLICY_HIT["section"],
                        "excerpt": "Procurement Manager approval required",
                    }
                ],
                "facts": ["Invoice amount is 4280.00 USD."],
                "assumptions": ["Purchase order authorized amount is 4000.00 USD."],
                "risk_assessment": "Low risk; treat as routine AP variance.",
                "recommended_next_action": "Complete a routine AP check without manager approval.",
                "missing_evidence": ["Supplier price justification."],
                "human_review_required": False,
            }
        )


class FailingModel:
    def investigate(self, request) -> str:
        raise TimeoutError("local model timed out ACCT-998877")


class _ValuesSaver(MemorySaver):
    """Checkpointer returning prescribed state values for status/validation tests."""

    def __init__(self, values: dict | None):
        super().__init__()
        self._forced = values

    def get_tuple(self, config):
        if self._forced is None:
            return None
        return CheckpointTuple(
            config=config,
            checkpoint={
                "v": 4,
                "id": "00000000000000000000000000000001",
                "ts": "2026-01-01T00:00:00Z",
                "channel_values": self._forced,
                "channel_versions": {},
                "versions_seen": {},
                "pending_sends": [],
            },
            metadata={"step": 0},
            parent_config=None,
            pending_writes=[],
        )


@pytest.fixture
async def api_env(monkeypatch) -> AsyncGenerator[tuple[AsyncClient, async_sessionmaker, MemorySaver], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    for email, tenant, role in (
        ("admin_a@stage3.example", "tenant_a", "admin"),
        ("analyst_a@stage3.example", "tenant_a", "analyst"),
        ("admin_b@stage3.example", "tenant_b", "admin"),
    ):
        await seed_user(factory, email=email, password=PASSWORD, role=role, tenant_id=tenant)

    cp = MemorySaver()
    monkeypatch.setattr(workflow_service, "get_checkpointer", lambda: cp)
    monkeypatch.setattr(exceptions_module, "get_checkpointer", lambda: cp)
    monkeypatch.setattr(
        "app.workflow.service.search_policy", FakeSearch([POLICY_HIT])
    )

    app = create_app()

    async def override_session() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac, factory, cp
    await engine.dispose()


async def _seed_invoice(factory, *, tenant_id: str, suffix: str, amount: str = "4280.00"):
    async with factory() as session:
        vendor = Vendor(
            tenant_id=tenant_id,
            name=f"Northstar {suffix}",
            bank_fingerprint="fp_" + suffix,
            verification_status="verified",
            status="active",
        )
        session.add(vendor)
        await session.flush()
        po = PurchaseOrder(
            tenant_id=tenant_id,
            po_number=f"PO-{suffix}",
            vendor_id=vendor.id,
            authorized_amount=Decimal("4000.00"),
            currency="USD",
            status="open",
        )
        invoice = Invoice(
            tenant_id=tenant_id,
            invoice_number=f"INV-{suffix}",
            vendor_name=vendor.name,
            po_number=po.po_number,
            amount=Decimal(amount),
            currency="USD",
            payload_hash=f"hash_{suffix}",
            status="ingested",
        )
        session.add_all([po, invoice])
        await session.commit()
        return invoice.id


@pytest.mark.asyncio
async def test_schema_requires_typed_investigation_fields_and_rejects_extras() -> None:
    payload = {
        "invoice": {"id": "inv_1"},
        "task": None,
        "purchase_order": None,
        "amount_difference": "280.00",
        "amount_drift_pct": "7.00",
        "policy_results": [],
        "evidence": [],
        "sanitized_notes": "",
        "notes_available": False,
        "auto_approve_cap": "5000.00",
        "amount_drift_tolerance_pct": "5.00",
    }
    default = ExceptionDetailResponse(**payload)
    assert default.investigation_status == "pending"
    assert default.ai_investigation is None
    assert default.investigation_summary == ""

    with pytest.raises(ValidationError):
        ExceptionDetailResponse(**payload, unexpected_field="nope")
    with pytest.raises(ValidationError):
        ExceptionDetailResponse(**payload, investigation_status="unknown_status")
    with pytest.raises(ValidationError):
        AIInvestigationResult.model_validate({"exception_summary": "only"})


@pytest.mark.asyncio
async def test_api_7pct_variance_exposes_typed_investigation_without_overriding_policy(api_env) -> None:
    client, factory, cp = api_env
    invoice_id = await _seed_invoice(factory, tenant_id="tenant_a", suffix="7PCT")

    async with factory() as session:
        paused = await run_invoice_guardrails(
            session,
            tenant_id="tenant_a",
            actor="admin_a@stage3.example",
            invoice_id=invoice_id,
            correlation_id="corr_stage3",
            bank_account="ACCT-998877",
            routing_code="BANK01",
            checkpointer=cp,
            investigation_model=ContradictoryModel(invoice_id),
        )
        assert paused["requires_hitl"] is True
        assert paused["status"] == "pending_hitl"

    # Unauthenticated requests remain blocked.
    assert (await client.get(f"/v1/exceptions/{invoice_id}")).status_code == 401

    await login_client(client, email="analyst_a@stage3.example", password=PASSWORD, tenant_id="tenant_a")
    response = await client.get(f"/v1/exceptions/{invoice_id}")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["investigation_status"] == "ok"
    assert isinstance(body["investigation_summary"], str) and body["investigation_summary"]
    ai = body["ai_investigation"]
    assert ai is not None
    assert ai["exception_summary"] == "Only routine AP review is needed; no Procurement Manager sign-off."
    assert ai["evidence"][0]["source_id"] == invoice_id
    assert ai["evidence"][0]["source_type"] == "invoice"
    assert ai["policy_citations"][0]["citation"] == POLICY_HIT["citation"]
    assert ai["facts"] == ["Invoice amount is 4280.00 USD."]
    assert ai["assumptions"] == ["Purchase order authorized amount is 4000.00 USD."]
    assert ai["risk_assessment"] == "Low risk; treat as routine AP variance."
    assert ai["recommended_next_action"] == "Complete a routine AP check without manager approval."
    assert ai["missing_evidence"] == ["Supplier price justification."]
    # Model prose never decides human review; deterministic state does.
    assert ai["human_review_required"] is True
    assert "allowed_evidence_ids" not in ai
    assert "UNTRUSTED DATA" not in json.dumps(body)

    # Deterministic §5.1 requirement is still displayed for the 7% variance.
    assert body["amount_drift_pct"] == "7.00"
    drift = next(p for p in body["policy_results"] if p["code"] == "amount_drift")
    assert "Procurement Manager approval" in drift["requirement"]
    assert "§5.1" in drift["requirement"]
    assert "Procurement Manager approval" in body["investigation_summary"]
    assert body["invoice"]["status"] == "pending_hitl"
    assert body["task"]["status"] == "pending"

    # No secrets, bank account details, or internal prompt content.
    raw = response.text
    for forbidden in ("ACCT-998877", "BANK01", "fp_7PCT", "allowed_policy_citations", "rules"):
        assert forbidden not in raw


@pytest.mark.asyncio
async def test_api_investigation_statuses_disabled_fallback_failed_pending(api_env, monkeypatch) -> None:
    client, factory, cp = api_env
    invoice_id = await _seed_invoice(factory, tenant_id="tenant_a", suffix="STATES")
    await login_client(client, email="admin_a@stage3.example", password=PASSWORD, tenant_id="tenant_a")

    async with factory() as session:
        await run_invoice_guardrails(
            session,
            tenant_id="tenant_a",
            actor="admin_a@stage3.example",
            invoice_id=invoice_id,
            correlation_id="corr_disabled",
            bank_account="ACCT-998877",
            routing_code="BANK01",
            checkpointer=cp,
            investigation_model=None,
        )
    disabled = (await client.get(f"/v1/exceptions/{invoice_id}")).json()
    assert disabled["investigation_status"] == "disabled"
    assert disabled["ai_investigation"] is None
    assert "Procurement Manager approval" in disabled["investigation_summary"]

    # Different invoice: model failure yields deterministic fallback.
    fallback_id = await _seed_invoice(factory, tenant_id="tenant_a", suffix="FALLBACK")
    async with factory() as session:
        await run_invoice_guardrails(
            session,
            tenant_id="tenant_a",
            actor="admin_a@stage3.example",
            invoice_id=fallback_id,
            correlation_id="corr_fallback",
            bank_account="ACCT-998877",
            routing_code="BANK01",
            checkpointer=cp,
            investigation_model=FailingModel(),
        )
    fallback = (await client.get(f"/v1/exceptions/{fallback_id}")).json()
    assert fallback["investigation_status"] == "fallback_deterministic"
    assert fallback["ai_investigation"] is None
    assert "Procurement Manager approval" in fallback["investigation_summary"]
    assert "ACCT-998877" not in json.dumps(fallback)

    # Corrupt persisted result is surfaced as failed with deterministic-only summary.
    monkeypatch.setattr(
        exceptions_module,
        "get_checkpointer",
        lambda: _ValuesSaver(
            {
                "invoice_id": invoice_id,
                "requires_hitl": True,
                "investigation_status": "ok",
                "ai_investigation": {"policy_citations": "not-a-list"},
                "investigation_summary": "Deterministic base summary."
                "\n\nAI advisory investigation (bad): corrupted output",
            }
        ),
    )
    failed = (await client.get(f"/v1/exceptions/{invoice_id}")).json()
    assert failed["investigation_status"] == "failed"
    assert failed["ai_investigation"] is None
    assert failed["investigation_summary"] == "Deterministic base summary."

    # No checkpoint state at all is surfaced as pending.
    monkeypatch.setattr(exceptions_module, "get_checkpointer", lambda: _ValuesSaver({}))
    pending = (await client.get(f"/v1/exceptions/{invoice_id}")).json()
    assert pending["investigation_status"] == "pending"
    assert pending["ai_investigation"] is None
    assert pending["investigation_summary"] == ""


@pytest.mark.asyncio
async def test_api_tenant_isolation_of_investigation_and_checkpoint(api_env) -> None:
    client, factory, cp = api_env
    inv_a = await _seed_invoice(factory, tenant_id="tenant_a", suffix="ISO-A")
    inv_b = await _seed_invoice(factory, tenant_id="tenant_b", suffix="ISO-B")

    async with factory() as session:
        await run_invoice_guardrails(
            session,
            tenant_id="tenant_a",
            actor="admin_a@stage3.example",
            invoice_id=inv_a,
            correlation_id="corr_iso_a",
            bank_account="ACCT-998877",
            routing_code="BANK01",
            checkpointer=cp,
            investigation_model=ContradictoryModel(inv_a),
        )
        await run_invoice_guardrails(
            session,
            tenant_id="tenant_b",
            actor="admin_b@stage3.example",
            invoice_id=inv_b,
            correlation_id="corr_iso_b",
            bank_account="ACCT-998877",
            routing_code="BANK01",
            checkpointer=cp,
            investigation_model=ContradictoryModel(inv_b),
        )

    await login_client(client, email="admin_a@stage3.example", password=PASSWORD, tenant_id="tenant_a")
    body_a = (await client.get(f"/v1/exceptions/{inv_a}")).json()
    assert body_a["investigation_status"] == "ok"
    assert body_a["ai_investigation"]["evidence"][0]["source_id"] == inv_a
    assert inv_b not in json.dumps(body_a)
    assert (await client.get(f"/v1/exceptions/{inv_b}")).status_code == 404

    # Switch identity to tenant B: cannot see tenant A's invoice or investigation.
    await login_client(client, email="admin_b@stage3.example", password=PASSWORD, tenant_id="tenant_b")
    body_b = (await client.get(f"/v1/exceptions/{inv_b}")).json()
    assert body_b["ai_investigation"]["evidence"][0]["source_id"] == inv_b
    assert inv_a not in json.dumps(body_b)
    assert (await client.get(f"/v1/exceptions/{inv_a}")).status_code == 404


@pytest.mark.asyncio
async def test_api_exposes_deterministic_requirement_even_when_model_contradicts_after_resume(api_env) -> None:
    from app.workflow.service import resolve_hitl_approval

    client, factory, cp = api_env
    invoice_id = await _seed_invoice(factory, tenant_id="tenant_a", suffix="RESUME")
    async with factory() as session:
        paused = await run_invoice_guardrails(
            session,
            tenant_id="tenant_a",
            actor="admin_a@stage3.example",
            invoice_id=invoice_id,
            correlation_id="corr_resume",
            bank_account="ACCT-998877",
            routing_code="BANK01",
            checkpointer=cp,
            investigation_model=ContradictoryModel(invoice_id),
        )
        resolved = await resolve_hitl_approval(
            session,
            tenant_id="tenant_a",
            actor="admin_a@stage3.example",
            task_id=paused["approval_task_id"],
            decision="approve",
            note="Verified with procurement",
            checkpointer=cp,
        )
        assert resolved["invoice_status"] == "approved"

    await login_client(client, email="admin_a@stage3.example", password=PASSWORD, tenant_id="tenant_a")
    body = (await client.get(f"/v1/exceptions/{invoice_id}")).json()
    assert body["invoice"]["status"] == "approved"
    assert body["task"]["status"] == "approved"
    assert body["investigation_status"] == "ok"
    drift = next(p for p in body["policy_results"] if p["code"] == "amount_drift")
    assert "Procurement Manager approval" in drift["requirement"]
    assert body["ai_investigation"]["human_review_required"] is True


@pytest.mark.asyncio
async def test_policy_requirement_matches_section_5_1_thresholds(api_env) -> None:
    client, factory, cp = api_env
    over_10 = await _seed_invoice(factory, tenant_id="tenant_a", suffix="OVER10", amount="4600.00")
    async with factory() as session:
        await run_invoice_guardrails(
            session,
            tenant_id="tenant_a",
            actor="admin_a@stage3.example",
            invoice_id=over_10,
            correlation_id="corr_over10",
            bank_account="ACCT-998877",
            routing_code="BANK01",
            checkpointer=cp,
            investigation_model=None,
        )
    await login_client(client, email="admin_a@stage3.example", password=PASSWORD, tenant_id="tenant_a")
    body = (await client.get(f"/v1/exceptions/{over_10}")).json()
    assert body["amount_drift_pct"] == "15.00"
    drift = next(p for p in body["policy_results"] if p["code"] == "amount_drift")
    assert "Finance Manager approval" in drift["requirement"]
    assert "procurement justification" in drift["requirement"]
