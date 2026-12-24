import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.rbac import Role
from app.auth.security import hash_password, normalize_email, verify_password
from app.shared.config import redact_text, settings
from app.shared.models import (
    AuditEvent,
    RefreshToken,
    TenantMembership,
    User,
    UserSession,
)


class RefreshReuseError(Exception):
    pass


class RefreshForbiddenError(Exception):
    pass


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _hash_refresh_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _new_refresh_token_value() -> str:
    return secrets.token_urlsafe(48)


async def _revoke_active_refresh_tokens(
    session: AsyncSession,
    session_id: str,
    now: datetime,
) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.session_id == session_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )


async def authenticate_and_create_session(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    tenant_id: str | None = None,
) -> tuple[User, TenantMembership, UserSession, str]:
    normalized = normalize_email(email)
    user = await session.scalar(select(User).where(User.email == normalized))
    password_hash = user.password_hash if user is not None else None
    valid = verify_password(password_hash, password)
    if user is None or not valid or not user.is_active:
        raise ValueError("Invalid email or password.")

    stmt = select(TenantMembership).where(TenantMembership.user_id == user.id)
    if tenant_id:
        stmt = stmt.where(TenantMembership.tenant_id == tenant_id)
    memberships = (await session.scalars(stmt.order_by(TenantMembership.tenant_id))).all()
    if not memberships:
        raise ValueError("Invalid email or password.")

    membership = memberships[0]
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=settings.refresh_token_ttl_days)
    db_session = UserSession(
        user_id=user.id,
        tenant_id=membership.tenant_id,
        csrf_token=secrets.token_urlsafe(32),
        expires_at=expires_at,
    )
    session.add(db_session)
    await session.flush()

    raw_refresh = _new_refresh_token_value()
    session.add(
        RefreshToken(
            session_id=db_session.id,
            token_hash=_hash_refresh_token(raw_refresh),
            expires_at=expires_at,
        )
    )
    await session.commit()
    await session.refresh(db_session)
    return user, membership, db_session, raw_refresh


async def rotate_refresh_session(
    session: AsyncSession,
    *,
    raw_refresh_token: str,
    csrf_token: str | None,
) -> tuple[User, TenantMembership, UserSession, str]:
    token_row = await session.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == _hash_refresh_token(raw_refresh_token)
        )
    )
    if token_row is None:
        raise RefreshReuseError("Refresh token is unknown.")

    db_session = await session.get(UserSession, token_row.session_id)
    if db_session is None:
        raise RefreshReuseError("Session is missing.")

    now = datetime.now(timezone.utc)

    # A token that was already rotated or revoked must never work again.
    # Presenting one indicates reuse, so revoke the whole session family.
    if token_row.revoked_at is not None:
        if db_session.revoked_at is None:
            db_session.revoked_at = now
        await _revoke_active_refresh_tokens(session, db_session.id, now)
        await session.commit()
        raise RefreshReuseError("Refresh token reuse detected.")

    if (
        _as_utc(token_row.expires_at) <= now
        or db_session.revoked_at is not None
        or _as_utc(db_session.expires_at) <= now
    ):
        token_row.revoked_at = now
        await session.commit()
        raise RefreshReuseError("Refresh token expired or session is revoked.")

    if not csrf_token or not secrets.compare_digest(csrf_token, db_session.csrf_token):
        raise RefreshForbiddenError("CSRF token missing or invalid.")

    user = await session.get(User, db_session.user_id)
    if user is None or not user.is_active:
        db_session.revoked_at = now
        await _revoke_active_refresh_tokens(session, db_session.id, now)
        await session.commit()
        raise RefreshReuseError("User account is not active.")

    membership = await session.scalar(
        select(TenantMembership).where(
            TenantMembership.user_id == user.id,
            TenantMembership.tenant_id == db_session.tenant_id,
        )
    )
    if membership is None:
        db_session.revoked_at = now
        await _revoke_active_refresh_tokens(session, db_session.id, now)
        await session.commit()
        raise RefreshReuseError("Tenant membership is missing.")

    new_expires_at = now + timedelta(days=settings.refresh_token_ttl_days)
    new_raw_refresh = _new_refresh_token_value()
    new_token = RefreshToken(
        session_id=db_session.id,
        token_hash=_hash_refresh_token(new_raw_refresh),
        expires_at=new_expires_at,
    )
    session.add(new_token)
    await session.flush()

    token_row.revoked_at = now
    token_row.replaced_by_id = new_token.id
    db_session.expires_at = new_expires_at
    await session.commit()
    await session.refresh(db_session)
    return user, membership, db_session, new_raw_refresh


async def find_session_for_logout(
    session: AsyncSession,
    *,
    refresh_token: str | None,
    access_token: str | None,
) -> UserSession | None:
    if refresh_token:
        token_row = await session.scalar(
            select(RefreshToken).where(
                RefreshToken.token_hash == _hash_refresh_token(refresh_token)
            )
        )
        if token_row is not None:
            db_session = await session.get(UserSession, token_row.session_id)
            if db_session is not None:
                return db_session

    if access_token:
        from app.auth.security import TokenError, decode_session_token

        try:
            payload = decode_session_token(access_token, verify_exp=False)
        except TokenError:
            return None
        session_id = str(payload.get("sid", ""))
        if session_id:
            return await session.get(UserSession, session_id)
    return None


async def revoke_session_and_tokens(session: AsyncSession, *, db_session: UserSession) -> None:
    now = datetime.now(timezone.utc)
    if db_session.revoked_at is None:
        db_session.revoked_at = now
    await _revoke_active_refresh_tokens(session, db_session.id, now)
    await session.commit()


async def revoke_session(session: AsyncSession, *, session_id: str) -> None:
    db_session = await session.get(UserSession, session_id)
    if db_session is not None:
        await revoke_session_and_tokens(session, db_session=db_session)


async def create_tenant_user(
    session: AsyncSession,
    *,
    tenant_id: str,
    email: str,
    password: str,
    role: Role,
    actor: str,
) -> tuple[User, TenantMembership]:
    normalized = normalize_email(email)
    existing = await session.scalar(select(User).where(User.email == normalized))
    if existing is not None:
        raise ValueError("A user with this email already exists.")

    user = User(email=normalized, password_hash=hash_password(password))
    session.add(user)
    await session.flush()

    membership = TenantMembership(user_id=user.id, tenant_id=tenant_id, role=role.value)
    session.add(membership)
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="user",
            entity_id=user.id,
            action="user_created",
            detail_redacted=redact_text(f"Created user {normalized} with role {role.value}"),
        )
    )
    await session.commit()
    await session.refresh(user)
    await session.refresh(membership)
    return user, membership


async def list_tenant_users(
    session: AsyncSession,
    *,
    tenant_id: str,
) -> list[tuple[User, TenantMembership]]:
    stmt = (
        select(User, TenantMembership)
        .join(TenantMembership, TenantMembership.user_id == User.id)
        .where(TenantMembership.tenant_id == tenant_id)
        .order_by(User.email)
    )
    rows = (await session.execute(stmt)).all()
    return [(user, membership) for user, membership in rows]


async def update_tenant_user_role(
    session: AsyncSession,
    *,
    tenant_id: str,
    target_user_id: str,
    role: Role,
    actor: str,
    actor_user_id: str,
) -> tuple[User, TenantMembership]:
    if target_user_id == actor_user_id:
        raise ValueError("You cannot change your own role.")

    membership = await session.scalar(
        select(TenantMembership).where(
            TenantMembership.user_id == target_user_id,
            TenantMembership.tenant_id == tenant_id,
        )
    )
    if membership is None:
        raise ValueError("User not found in this tenant.")
    user = await session.get(User, target_user_id)
    if user is None:
        raise ValueError("User not found in this tenant.")

    previous_role = membership.role
    membership.role = role.value
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="user",
            entity_id=user.id,
            action="user_role_updated",
            detail_redacted=redact_text(f"Changed role for {user.email} from {previous_role} to {role.value}"),
        )
    )
    await session.commit()
    await session.refresh(membership)
    return user, membership


async def bootstrap_admin(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    tenant_id: str,
) -> bool:
    user_count = await session.scalar(select(func.count()).select_from(User))
    if user_count and user_count > 0:
        return False
    await create_tenant_user(
        session,
        tenant_id=tenant_id,
        email=email,
        password=password,
        role=Role.ADMIN,
        actor="system_bootstrap",
    )
    return True
