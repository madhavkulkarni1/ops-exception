import hmac
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.rbac import Role, has_permission
from app.auth.security import SESSION_COOKIE, TokenError, decode_session_token
from app.shared.database import get_db_session
from app.shared.errors import DomainError
from app.shared.models import TenantMembership, User, UserSession

_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@dataclass(frozen=True)
class Identity:
    user_id: str
    email: str
    tenant_id: str
    role: Role
    session_id: str
    csrf_token: str


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


async def get_current_identity(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    x_tenant_id: str | None = Header(default=None),
    x_csrf_token: str | None = Header(default=None),
) -> Identity:
    token = request.cookies.get(SESSION_COOKIE)
    auth_source = "cookie"
    if not token:
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
            auth_source = "bearer"
    if not token:
        raise DomainError(title="Unauthorized", detail="Authentication required.", status_code=401)

    try:
        payload = decode_session_token(token)
    except TokenError as exc:
        raise DomainError(title="Unauthorized", detail="Invalid or expired session.", status_code=401) from exc

    user_id = str(payload.get("sub", ""))
    session_id = str(payload.get("sid", ""))
    tenant_id = str(payload.get("tid", ""))

    db_session = await session.get(UserSession, session_id)
    now = datetime.now(timezone.utc)
    if (
        db_session is None
        or db_session.user_id != user_id
        or db_session.tenant_id != tenant_id
        or db_session.revoked_at is not None
        or _as_utc(db_session.expires_at) <= now
    ):
        raise DomainError(title="Unauthorized", detail="Session is no longer valid.", status_code=401)

    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        raise DomainError(title="Unauthorized", detail="User account is not active.", status_code=401)

    if (
        auth_source == "cookie"
        and request.method.upper() in _UNSAFE_METHODS
        and (not x_csrf_token or not hmac.compare_digest(x_csrf_token, db_session.csrf_token))
    ):
        raise DomainError(title="Forbidden", detail="CSRF token missing or invalid.", status_code=403)

    # A tenant header is only a selector hint. It can never override the verified
    # tenant bound to the session, and the actor always comes from the session.
    if x_tenant_id and x_tenant_id != tenant_id:
        raise DomainError(
            title="Forbidden",
            detail="Tenant header cannot override the authenticated tenant.",
            status_code=403,
        )

    membership = await session.scalar(
        select(TenantMembership).where(
            TenantMembership.user_id == user.id,
            TenantMembership.tenant_id == tenant_id,
        )
    )
    if membership is None:
        raise DomainError(title="Forbidden", detail="Tenant membership is required.", status_code=403)

    try:
        role = Role(membership.role)
    except ValueError as exc:
        raise DomainError(title="Forbidden", detail="Role assignment is invalid.", status_code=403) from exc

    return Identity(
        user_id=user.id,
        email=user.email,
        tenant_id=membership.tenant_id,
        role=role,
        session_id=db_session.id,
        csrf_token=db_session.csrf_token,
    )


def require_permission(permission: str):
    async def dependency(identity: Identity = Depends(get_current_identity)) -> Identity:
        if not has_permission(identity.role.value, permission):
            raise DomainError(
                title="Forbidden",
                detail="Your role is not allowed to perform this action.",
                status_code=403,
            )
        return identity

    return dependency
