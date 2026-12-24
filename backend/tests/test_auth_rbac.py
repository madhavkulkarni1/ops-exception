from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from auth_helpers import login_client, seed_user
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.security import JWT_ISSUER, decode_session_token, signing_key
from app.main import create_app
from app.shared.database import Base, get_db_session
from app.shared.models import RefreshToken, User, UserSession
from app.workflow import service as workflow_service

PASSWORD = "ValidPassw0rd!123"
MakeUser = Callable[..., Awaitable[str]]


@pytest.fixture
async def env() -> AsyncGenerator[tuple[AsyncClient, MakeUser, async_sessionmaker[AsyncSession]], None]:
    test_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    app = create_app()

    async def override_session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_session

    async def make_user(
        email: str,
        role: str,
        tenant_id: str = "tenant_default",
        password: str = PASSWORD,
    ) -> str:
        return await seed_user(
            session_factory,
            email=email,
            password=password,
            role=role,
            tenant_id=tenant_id,
        )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, make_user, session_factory

    await test_engine.dispose()


@pytest.fixture
def memory_checkpointer(monkeypatch: pytest.MonkeyPatch) -> MemorySaver:
    saver = MemorySaver()
    monkeypatch.setattr(workflow_service, "get_checkpointer", lambda: saver)
    return saver


def invoice_payload(number: str = "INV-100", key: str = "idem-100") -> dict:
    return {
        "idempotency_key": key,
        "invoice_number": number,
        "vendor_name": "Unknown Vendor",
        "amount": "100.00",
        "currency": "USD",
    }


async def create_pending_task(client: AsyncClient) -> str:
    ingested = await client.post("/v1/ingestion/invoices", json=invoice_payload())
    assert ingested.status_code == 201, ingested.text
    invoice_id = ingested.json()["invoice_id"]
    evaluated = await client.post("/v1/workflow/invoices/evaluate", json={"invoice_id": invoice_id})
    assert evaluated.status_code == 200, evaluated.text
    task_id = evaluated.json()["approval_task_id"]
    assert task_id is not None
    return task_id


@pytest.mark.asyncio
async def test_unauthenticated_requests_return_401(env) -> None:
    client, _, _ = env
    assert (await client.get("/v1/auth/me")).status_code == 401
    assert (await client.get("/v1/ingestion/invoices")).status_code == 401
    assert (await client.get("/v1/approvals")).status_code == 401
    assert (await client.get("/v1/admin/users")).status_code == 401
    assert (await client.post("/v1/ingestion/invoices", json=invoice_payload())).status_code == 401
    assert (await client.get("/health/live")).status_code == 200


@pytest.mark.asyncio
async def test_invalid_login_credentials_rejected(env) -> None:
    client, make_user, _ = env
    await make_user("analyst@test.example", "analyst")

    wrong = await client.post(
        "/v1/auth/login",
        json={"email": "analyst@test.example", "password": "WrongPassword123!"},
    )
    unknown = await client.post(
        "/v1/auth/login",
        json={"email": "nobody@test.example", "password": PASSWORD},
    )
    other_tenant = await client.post(
        "/v1/auth/login",
        json={"email": "analyst@test.example", "password": PASSWORD, "tenant_id": "tenant_other"},
    )
    assert wrong.status_code == 401
    assert unknown.status_code == 401
    assert other_tenant.status_code == 401
    assert wrong.json()["detail"] == unknown.json()["detail"]


@pytest.mark.asyncio
async def test_valid_login_session_and_logout(env) -> None:
    client, make_user, session_factory = env
    user_id = await make_user("analyst@test.example", "analyst", "tenant_default")

    login = await client.post(
        "/v1/auth/login",
        json={"email": "ANALYST@test.example", "password": PASSWORD},
    )
    assert login.status_code == 200
    body = login.json()
    assert body["user_id"] == user_id
    assert body["email"] == "analyst@test.example"
    assert body["tenant_id"] == "tenant_default"
    assert body["role"] == "analyst"
    assert "invoices:ingest" in body["permissions"]
    assert "approvals:resolve" not in body["permissions"]

    set_cookie = login.headers.get("set-cookie", "").lower()
    assert "opsex_session=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    async with session_factory() as session:
        user = (await session.scalars(select(User).where(User.id == user_id))).one()
        assert user.password_hash != PASSWORD
        assert user.password_hash.startswith("$argon2")

    client.headers["X-CSRF-Token"] = body["csrf_token"]
    me = await client.get("/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["user_id"] == user_id

    logout = await client.post("/v1/auth/logout")
    assert logout.status_code == 204
    assert (await client.get("/v1/auth/me")).status_code == 401

    async with session_factory() as session:
        sessions = (await session.scalars(select(UserSession))).all()
        assert sessions and sessions[0].revoked_at is not None
        refresh_rows = (await session.scalars(select(RefreshToken))).all()
        assert refresh_rows and all(row.revoked_at is not None for row in refresh_rows)


@pytest.mark.asyncio
async def test_tampered_token_and_missing_csrf_rejected(env) -> None:
    client, make_user, _ = env
    await make_user("analyst@test.example", "analyst")
    await login_client(client, email="analyst@test.example", password=PASSWORD)

    csrf = client.headers.pop("X-CSRF-Token")
    missing_csrf = await client.post("/v1/ingestion/invoices", json=invoice_payload())
    assert missing_csrf.status_code == 403
    client.headers["X-CSRF-Token"] = csrf

    original_cookie = client.cookies.get("opsex_session")
    assert original_cookie is not None
    client.cookies.clear()
    client.cookies.set("opsex_session", original_cookie[:-2] + "xx")
    tampered = await client.get("/v1/auth/me")
    assert tampered.status_code == 401


@pytest.mark.asyncio
async def test_analyst_cannot_resolve_approvals(env, memory_checkpointer) -> None:
    client, make_user, _ = env
    await make_user("analyst@test.example", "analyst")
    await make_user("approver@test.example", "approver")
    await login_client(client, email="analyst@test.example", password=PASSWORD)
    task_id = await create_pending_task(client)

    # Analysts can view approval tasks but cannot resolve them.
    analyst_list = await client.get("/v1/approvals")
    assert analyst_list.status_code == 200
    assert any(item["task_id"] == task_id for item in analyst_list.json())

    resolve = await client.post(
        f"/v1/approvals/{task_id}/resolve",
        json={"decision": "approve", "note": "Should not be allowed"},
    )
    assert resolve.status_code == 403

    await login_client(client, email="approver@test.example", password=PASSWORD)
    listed = await client.get("/v1/approvals")
    assert listed.status_code == 200
    assert any(item["task_id"] == task_id for item in listed.json())


@pytest.mark.asyncio
async def test_approver_can_resolve_authorized_pending_approval(env, memory_checkpointer) -> None:
    client, make_user, _ = env
    await make_user("analyst@test.example", "analyst")
    await make_user("approver@test.example", "approver")
    await login_client(client, email="analyst@test.example", password=PASSWORD)
    task_id = await create_pending_task(client)

    await login_client(client, email="approver@test.example", password=PASSWORD)
    resolved = await client.post(
        f"/v1/approvals/{task_id}/resolve",
        json={"decision": "approve", "note": "Reviewed and approved"},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["task_status"] == "approved"
    assert resolved.json()["invoice_status"] == "approved"

    audit = await client.get(f"/v1/ingestion/invoices/{resolved.json()['invoice_id']}/audit")
    assert audit.status_code == 200
    hitl_events = [item for item in audit.json() if item["action"] == "hitl_approve"]
    assert hitl_events and hitl_events[0]["actor"] == "approver@test.example"


@pytest.mark.asyncio
async def test_auditor_is_read_only(env, memory_checkpointer) -> None:
    client, make_user, _ = env
    await make_user("admin@test.example", "admin")
    await make_user("auditor@test.example", "auditor")
    await login_client(client, email="admin@test.example", password=PASSWORD)
    ingested = await client.post("/v1/ingestion/invoices", json=invoice_payload())
    assert ingested.status_code == 201
    invoice_id = ingested.json()["invoice_id"]
    evaluated = await client.post("/v1/workflow/invoices/evaluate", json={"invoice_id": invoice_id})
    task_id = evaluated.json()["approval_task_id"]

    await login_client(client, email="auditor@test.example", password=PASSWORD)
    assert (await client.get("/v1/ingestion/invoices")).status_code == 200
    assert (await client.get("/v1/approvals")).status_code == 200
    assert (await client.get(f"/v1/ingestion/invoices/{invoice_id}/audit")).status_code == 200

    assert (
        await client.post(
            "/v1/ingestion/invoices",
            json=invoice_payload("INV-200", "idem-200"),
        )
    ).status_code == 403
    assert (
        await client.post("/v1/workflow/invoices/evaluate", json={"invoice_id": invoice_id})
    ).status_code == 403
    assert (
        await client.post(
            f"/v1/approvals/{task_id}/resolve",
            json={"decision": "approve", "note": "Auditor cannot approve"},
        )
    ).status_code == 403
    assert (await client.get("/v1/admin/users")).status_code == 403
    assert (
        await client.post(
            "/v1/admin/users",
            json={"email": "new@test.example", "password": PASSWORD, "role": "analyst"},
        )
    ).status_code == 403


@pytest.mark.asyncio
async def test_only_admin_can_manage_users(env) -> None:
    client, make_user, _ = env
    await make_user("admin@test.example", "admin")
    await make_user("analyst@test.example", "analyst")
    await make_user("approver@test.example", "approver")
    await make_user("auditor@test.example", "auditor")

    for email in ("analyst@test.example", "approver@test.example", "auditor@test.example"):
        await login_client(client, email=email, password=PASSWORD)
        assert (await client.get("/v1/admin/users")).status_code == 403
        assert (
            await client.post(
                "/v1/admin/users",
                json={"email": f"x-{email}", "password": PASSWORD, "role": "admin"},
            )
        ).status_code == 403

    await login_client(client, email="admin@test.example", password=PASSWORD)
    created = await client.post(
        "/v1/admin/users",
        json={"email": "new.analyst@test.example", "password": PASSWORD, "role": "analyst"},
    )
    assert created.status_code == 201, created.text
    new_user = created.json()
    assert new_user["tenant_id"] == "tenant_default"
    assert new_user["role"] == "analyst"

    listed = await client.get("/v1/admin/users")
    assert listed.status_code == 200
    assert {u["email"] for u in listed.json()} >= {"admin@test.example", "new.analyst@test.example"}

    promoted = await client.patch(
        f"/v1/admin/users/{new_user['user_id']}/role",
        json={"role": "approver"},
    )
    assert promoted.status_code == 200
    assert promoted.json()["role"] == "approver"

    # Admin cannot escalate tenant or change own role.
    me = (await client.get("/v1/auth/me")).json()
    self_change = await client.patch(
        f"/v1/admin/users/{me['user_id']}/role",
        json={"role": "auditor"},
    )
    assert self_change.status_code == 400

    extra_field = await client.post(
        "/v1/admin/users",
        json={
            "email": "bad@test.example",
            "password": PASSWORD,
            "role": "analyst",
            "tenant_id": "tenant_b",
        },
    )
    assert extra_field.status_code == 422


@pytest.mark.asyncio
async def test_cross_tenant_access_rejected(env, memory_checkpointer) -> None:
    client, make_user, _ = env
    await make_user("analyst_a@test.example", "analyst", "tenant_a")
    await make_user("approver_a@test.example", "approver", "tenant_a")
    await make_user("admin_b@test.example", "admin", "tenant_b")
    await make_user("approver_b@test.example", "approver", "tenant_b")

    await login_client(client, email="analyst_a@test.example", password=PASSWORD)
    task_id = await create_pending_task(client)
    invoices_a = (await client.get("/v1/ingestion/invoices")).json()
    invoice_id = invoices_a[0]["id"]

    await login_client(client, email="approver_b@test.example", password=PASSWORD)
    assert (await client.get("/v1/ingestion/invoices")).json() == []
    assert (await client.get(f"/v1/ingestion/invoices/{invoice_id}/audit")).status_code == 404
    assert (
        await client.post(f"/v1/approvals/{task_id}/resolve", json={"decision": "approve", "note": "x"})
    ).status_code == 404
    assert (await client.get("/v1/approvals")).json() == []

    await login_client(client, email="admin_b@test.example", password=PASSWORD)
    assert (await client.get("/v1/admin/users")).json()[0]["email"] == "admin_b@test.example"


@pytest.mark.asyncio
async def test_headers_cannot_override_authenticated_identity(env) -> None:
    client, make_user, _ = env
    await make_user("analyst_a@test.example", "analyst", "tenant_a")
    await make_user("analyst_b@test.example", "analyst", "tenant_b")
    await make_user("admin_a@test.example", "admin", "tenant_a")
    await login_client(client, email="analyst_a@test.example", password=PASSWORD)

    override_tenant = await client.get(
        "/v1/ingestion/invoices",
        headers={"X-Tenant-Id": "tenant_b"},
    )
    assert override_tenant.status_code == 403

    spoofed = await client.post(
        "/v1/ingestion/invoices",
        headers={"X-Actor-Id": "spoofed_actor", "X-Tenant-Id": "tenant_a"},
        json=invoice_payload("INV-SPOOF", "idem-spoof"),
    )
    assert spoofed.status_code == 201, spoofed.text
    invoice_id = spoofed.json()["invoice_id"]

    await login_client(client, email="admin_a@test.example", password=PASSWORD)
    audit = await client.get(f"/v1/ingestion/invoices/{invoice_id}/audit")
    assert audit.status_code == 200
    assert audit.json()[0]["actor"] == "analyst_a@test.example"

    await login_client(client, email="analyst_b@test.example", password=PASSWORD)
    assert (await client.get("/v1/ingestion/invoices")).json() == []


def _expired_access_token(payload: dict) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "iss": JWT_ISSUER,
            "sub": payload["sub"],
            "sid": payload["sid"],
            "tid": payload["tid"],
            "iat": int((now - timedelta(minutes=20)).timestamp()),
            "exp": int((now - timedelta(minutes=5)).timestamp()),
        },
        signing_key(),
        algorithm="HS256",
    )


@pytest.mark.asyncio
async def test_access_and_refresh_token_lifetimes(env) -> None:
    client, make_user, session_factory = env
    await make_user("analyst@test.example", "analyst")
    await login_client(client, email="analyst@test.example", password=PASSWORD)

    access_cookie = client.cookies.get("opsex_session")
    refresh_cookie = client.cookies.get("opsex_refresh")
    assert access_cookie is not None and refresh_cookie is not None
    payload = decode_session_token(access_cookie)
    assert payload["exp"] - payload["iat"] == 15 * 60

    async with session_factory() as session:
        row = (await session.scalars(select(RefreshToken))).one()
        expires_at = row.expires_at
        created_at = row.created_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        assert abs((expires_at - created_at).total_seconds() - 7 * 24 * 3600) < 60

    # An expired access token is rejected even when the session is still valid.
    expired = _expired_access_token(payload)
    client.cookies.clear()
    client.cookies.set("opsex_session", expired)
    assert (await client.get("/v1/auth/me")).status_code == 401


@pytest.mark.asyncio
async def test_refresh_expiry_csrf_and_rotation_with_reuse_detection(env) -> None:
    client, make_user, session_factory = env
    await make_user("analyst@test.example", "analyst")
    login_data = await login_client(client, email="analyst@test.example", password=PASSWORD)
    csrf = login_data["csrf_token"]
    old_refresh = client.cookies.get("opsex_refresh")
    assert old_refresh is not None

    # Refresh requires the CSRF token.
    saved_csrf = client.headers.pop("X-CSRF-Token")
    no_csrf = await client.post("/v1/auth/refresh")
    assert no_csrf.status_code == 403
    client.headers["X-CSRF-Token"] = saved_csrf

    # Successful refresh rotates the refresh token and issues a 15-minute access token.
    refreshed = await client.post("/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["csrf_token"] == csrf
    new_refresh = client.cookies.get("opsex_refresh")
    new_access = client.cookies.get("opsex_session")
    assert new_refresh is not None and new_refresh != old_refresh
    assert new_access is not None
    new_payload = decode_session_token(new_access)
    assert new_payload["exp"] - new_payload["iat"] == 15 * 60

    async with session_factory() as session:
        rows = (await session.scalars(select(RefreshToken))).all()
        assert len(rows) == 2
        revoked = [row for row in rows if row.revoked_at is not None]
        active = [row for row in rows if row.revoked_at is None]
        assert len(revoked) == 1 and len(active) == 1
        assert revoked[0].replaced_by_id == active[0].id

    # Reusing the old rotated token is rejected and revokes the session family.
    client.cookies.clear()
    client.cookies.set("opsex_refresh", old_refresh)
    reuse = await client.post("/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert reuse.status_code == 401

    # The newest refresh token is now invalid too.
    client.cookies.clear()
    client.cookies.set("opsex_refresh", new_refresh)
    after_reuse = await client.post("/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert after_reuse.status_code == 401

    async with session_factory() as session:
        sessions = (await session.scalars(select(UserSession))).all()
        assert sessions and sessions[0].revoked_at is not None
        rows = (await session.scalars(select(RefreshToken))).all()
        assert all(row.revoked_at is not None for row in rows)


@pytest.mark.asyncio
async def test_expired_refresh_token_is_rejected(env) -> None:
    client, make_user, session_factory = env
    await make_user("analyst@test.example", "analyst")
    login_data = await login_client(client, email="analyst@test.example", password=PASSWORD)
    csrf = login_data["csrf_token"]

    async with session_factory() as session:
        row = (await session.scalars(select(RefreshToken))).one()
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        await session.commit()

    expired = await client.post("/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert expired.status_code == 401


@pytest.mark.asyncio
async def test_revoked_refresh_token_is_rejected_after_logout(env) -> None:
    client, make_user, _ = env
    await make_user("analyst@test.example", "analyst")
    login_data = await login_client(client, email="analyst@test.example", password=PASSWORD)
    csrf = login_data["csrf_token"]
    old_refresh = client.cookies.get("opsex_refresh")
    assert old_refresh is not None

    logout = await client.post("/v1/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logout.status_code == 204

    client.cookies.clear()
    client.cookies.set("opsex_refresh", old_refresh)
    rejected = await client.post("/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert rejected.status_code == 401
    assert (await client.get("/v1/auth/me")).status_code == 401


@pytest.mark.asyncio
async def test_csrf_recovery_after_page_reload(env) -> None:
    client, make_user, _ = env
    await make_user("analyst@test.example", "analyst")
    login_data = await login_client(client, email="analyst@test.example", password=PASSWORD)
    csrf = login_data["csrf_token"]

    # A browser reload loses in-memory state but keeps cookies. /me returns the CSRF token again.
    client.headers.pop("X-CSRF-Token", None)
    me = await client.get("/v1/auth/me")
    assert me.status_code == 200
    recovered = me.json()["csrf_token"]
    assert recovered == csrf

    client.headers["X-CSRF-Token"] = recovered
    created = await client.post("/v1/ingestion/invoices", json=invoice_payload())
    assert created.status_code == 201, created.text

    # After the access token expires, the refresh cookie and recovered CSRF token restore the session.
    access_payload = decode_session_token(client.cookies.get("opsex_session"))
    expired = _expired_access_token(access_payload)
    refresh_cookie = client.cookies.get("opsex_refresh")
    assert refresh_cookie is not None
    client.cookies.clear()
    client.cookies.set("opsex_session", expired)
    client.cookies.set("opsex_refresh", refresh_cookie)
    assert (await client.get("/v1/auth/me")).status_code == 401

    refreshed = await client.post("/v1/auth/refresh", headers={"X-CSRF-Token": recovered})
    assert refreshed.status_code == 200, refreshed.text
    assert (await client.get("/v1/auth/me")).status_code == 200
