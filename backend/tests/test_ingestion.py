from collections.abc import AsyncGenerator

import pytest
from auth_helpers import login_client, seed_user
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.main import create_app
from app.shared.database import Base, get_db_session

PASSWORD = "ValidPassw0rd!123"


@pytest.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    test_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    await seed_user(
        session_factory,
        email="analyst_default@test.example",
        password=PASSWORD,
        role="analyst",
        tenant_id="tenant_default",
    )
    await seed_user(
        session_factory,
        email="admin_default@test.example",
        password=PASSWORD,
        role="admin",
        tenant_id="tenant_default",
    )
    await seed_user(
        session_factory,
        email="analyst_a@test.example",
        password=PASSWORD,
        role="analyst",
        tenant_id="tenant_a",
    )
    await seed_user(
        session_factory,
        email="admin_b@test.example",
        password=PASSWORD,
        role="admin",
        tenant_id="tenant_b",
    )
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
    await login_client(client, email="analyst_default@test.example", password=PASSWORD)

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

    # Analysts cannot view audit logs; switch to an admin in the same tenant.
    await login_client(client, email="admin_default@test.example", password=PASSWORD)
    audit_resp = await client.get(f"/v1/ingestion/invoices/{data1['invoice_id']}/audit")
    assert audit_resp.status_code == 200
    actions = [item["action"] for item in audit_resp.json()]
    assert actions == ["invoice_ingested", "ingestion_replay_deduplicated"]
    # Audit actor comes from the authenticated session, not a request header.
    assert all(item["actor"] == "analyst_default@test.example" for item in audit_resp.json())

    trace_resp = await client.get(f"/v1/ingestion/traces/{data1['correlation_id']}")
    assert trace_resp.status_code == 200
    assert "sk_test_secret_123" not in trace_resp.text
    assert "[REDACTED]" in trace_resp.text


@pytest.mark.asyncio
async def test_strict_schema_and_tenant_isolation(client: AsyncClient) -> None:
    await login_client(client, email="analyst_default@test.example", password=PASSWORD)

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

    await login_client(client, email="analyst_a@test.example", password=PASSWORD)
    created = (
        await client.post(
            "/v1/ingestion/invoices",
            json={
                "idempotency_key": "idem-ta-1",
                "invoice_number": "INV-TA-1",
                "vendor_name": "Vendor A",
                "amount": "250.00",
            },
        )
    ).json()

    await login_client(client, email="admin_b@test.example", password=PASSWORD)
    other_tenant_resp = await client.get(f"/v1/ingestion/invoices/{created['invoice_id']}/audit")
    assert other_tenant_resp.status_code == 404

    # Tenant header cannot override the authenticated tenant.
    spoof_resp = await client.get(
        "/v1/ingestion/invoices",
        headers={"X-Tenant-Id": "tenant_a"},
    )
    assert spoof_resp.status_code == 403
