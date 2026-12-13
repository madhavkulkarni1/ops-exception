from collections.abc import AsyncGenerator
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.main import create_app
from app.shared.database import Base, get_db_session


@pytest.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    test_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    app = create_app()

    async def override_session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_session

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac

    await test_engine.dispose()


@pytest.mark.asyncio
async def test_idempotent_invoice_ingestion(client: AsyncClient) -> None:
    payload = {
        "idempotency_key": "idem-inv-1001",
        "invoice_number": "INV-1001",
        "vendor_name": "Acme Hardware",
        "po_number": "PO-501",
        "amount": "1250.00",
        "currency": "USD",
        "sender_email": "billing@acme.example",
        "raw_notes": "api_key=sk_test_secret_123",
    }

    r1 = await client.post("/v1/ingestion/invoices", json=payload)
    assert r1.status_code == 201
    data1 = r1.json()
    assert data1["idempotent_replay"] is False

    r2 = await client.post("/v1/ingestion/invoices", json=payload)
    assert r2.status_code == 201
    data2 = r2.json()
    assert data2["invoice_id"] == data1["invoice_id"]
    assert data2["idempotent_replay"] is True

    audit_resp = await client.get(f"/v1/ingestion/invoices/{data1['invoice_id']}/audit")
    assert audit_resp.status_code == 200
    actions = [item["action"] for item in audit_resp.json()]
    assert actions == ["invoice_ingested", "ingestion_replay_deduplicated"]

    trace_resp = await client.get(f"/v1/ingestion/traces/{data1['correlation_id']}")
    assert trace_resp.status_code == 200
    assert "sk_test_secret_123" not in trace_resp.text
    assert "[REDACTED]" in trace_resp.text


@pytest.mark.asyncio
async def test_strict_schema_and_tenant_isolation(client: AsyncClient) -> None:
    bad_resp = await client.post(
        "/v1/ingestion/invoices",
        json={
            "idempotency_key": "idem-bad-1",
            "invoice_number": "INV-BAD",
            "vendor_name": "Vendor X",
            "amount": "100.00",
            "unexpected_field": "not_allowed",
        },
    )
    assert bad_resp.status_code == 422

    created = (
        await client.post(
            "/v1/ingestion/invoices",
            headers={"X-Tenant-Id": "tenant_a"},
            json={
                "idempotency_key": "idem-ta-1",
                "invoice_number": "INV-TA-1",
                "vendor_name": "Vendor A",
                "amount": "250.00",
            },
        )
    ).json()

    other_tenant_resp = await client.get(
        f"/v1/ingestion/invoices/{created['invoice_id']}/audit",
        headers={"X-Tenant-Id": "tenant_b"},
    )
    assert other_tenant_resp.status_code == 404