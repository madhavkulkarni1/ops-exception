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
    for email, tenant in (
        ("admin_x@test.example", "tenant_x"),
        ("admin_a@test.example", "tenant_a"),
        ("admin_b@test.example", "tenant_b"),
    ):
        await seed_user(session_factory, email=email, password=PASSWORD, role="admin", tenant_id=tenant)
    app = create_app()

    async def override_session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_session

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac

    await test_engine.dispose()


@pytest.mark.asyncio
async def test_invoice_and_approval_listing(client: AsyncClient) -> None:
    # Test empty results initially
    await login_client(client, email="admin_x@test.example", password=PASSWORD)
    res_invoices_empty = await client.get("/v1/ingestion/invoices")
    assert res_invoices_empty.status_code == 200
    assert res_invoices_empty.json() == []

    res_approvals_empty = await client.get("/v1/approvals")
    assert res_approvals_empty.status_code == 200
    assert res_approvals_empty.json() == []

    # Ingest an invoice for tenant_a
    await login_client(client, email="admin_a@test.example", password=PASSWORD)
    payload = {
        "idempotency_key": "idem-list-1",
        "invoice_number": "INV-L-01",
        "vendor_name": "Vendor List",
        "amount": "1500.00",
        "currency": "USD",
    }
    r = await client.post("/v1/ingestion/invoices", json=payload)
    assert r.status_code == 201

    # List invoices for tenant_a
    res_invoices = await client.get("/v1/ingestion/invoices")
    assert res_invoices.status_code == 200
    invoices = res_invoices.json()
    assert len(invoices) == 1
    assert invoices[0]["invoice_number"] == "INV-L-01"

    # Tenant isolation check: tenant_b should see 0 invoices
    await login_client(client, email="admin_b@test.example", password=PASSWORD)
    res_invoices_b = await client.get("/v1/ingestion/invoices")
    assert res_invoices_b.status_code == 200
    assert res_invoices_b.json() == []
