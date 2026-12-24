from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.security import hash_password
from app.shared.models import TenantMembership, User


async def seed_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    email: str,
    password: str,
    role: str,
    tenant_id: str = "tenant_default",
) -> str:
    async with session_factory() as session:
        user = User(email=email.lower(), password_hash=hash_password(password))
        session.add(user)
        await session.flush()
        session.add(TenantMembership(user_id=user.id, tenant_id=tenant_id, role=role))
        await session.commit()
        return user.id


async def login_client(
    client: AsyncClient,
    *,
    email: str,
    password: str,
    tenant_id: str | None = None,
) -> dict:
    payload: dict[str, str] = {"email": email, "password": password}
    if tenant_id is not None:
        payload["tenant_id"] = tenant_id
    response = await client.post("/v1/auth/login", json=payload)
    assert response.status_code == 200, response.text
    data = response.json()
    client.headers["X-CSRF-Token"] = data["csrf_token"]
    return data
