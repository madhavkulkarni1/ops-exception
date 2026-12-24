import secrets
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Response

from app.shared.config import settings

SESSION_COOKIE = "opsex_session"
REFRESH_COOKIE = "opsex_refresh"
CSRF_COOKIE = "opsex_csrf"
JWT_ALGORITHM = "HS256"
JWT_ISSUER = "opsexception-agent"

_PH = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)
_DUMMY_HASH = _PH.hash("timing-equalization-dummy-password")
_EPHEMERAL_KEY = secrets.token_urlsafe(48)


class TokenError(Exception):
    pass


def normalize_email(email: str) -> str:
    return email.strip().lower()


def hash_password(password: str) -> str:
    return _PH.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    target = password_hash or _DUMMY_HASH
    try:
        _PH.verify(target, password)
        return password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def _is_production() -> bool:
    return settings.environment.strip().lower() in {"production", "prod"}


def signing_key() -> str:
    configured = settings.session_secret_key.get_secret_value()
    if configured:
        if _is_production() and len(configured) < 32:
            raise RuntimeError("SESSION_SECRET_KEY must be at least 32 characters in production.")
        return configured
    if _is_production():
        raise RuntimeError("SESSION_SECRET_KEY must be set in production.")
    return _EPHEMERAL_KEY


def create_session_token(*, session_id: str, user_id: str, tenant_id: str) -> tuple[str, datetime]:
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=settings.access_token_ttl_minutes)
    payload = {
        "iss": JWT_ISSUER,
        "sub": user_id,
        "sid": session_id,
        "tid": tenant_id,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, signing_key(), algorithm=JWT_ALGORITHM)
    return token, expires_at


def decode_session_token(token: str, *, verify_exp: bool = True) -> dict:
    try:
        return jwt.decode(
            token,
            signing_key(),
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            options={
                "require": ["iss", "sub", "sid", "tid", "iat", "exp"],
                "verify_exp": verify_exp,
            },
        )
    except jwt.InvalidTokenError as exc:
        raise TokenError("Invalid or expired session token.") from exc


def _secure_cookie() -> bool:
    return settings.cookie_secure or _is_production()


def set_session_cookies(
    response: Response,
    *,
    token: str,
    refresh_token: str,
    csrf_token: str,
) -> None:
    access_max_age = settings.access_token_ttl_minutes * 60
    refresh_max_age = settings.refresh_token_ttl_days * 24 * 60 * 60
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=access_max_age,
        httponly=True,
        secure=_secure_cookie(),
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        REFRESH_COOKIE,
        refresh_token,
        max_age=refresh_max_age,
        httponly=True,
        secure=_secure_cookie(),
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token,
        max_age=refresh_max_age,
        httponly=False,
        secure=_secure_cookie(),
        samesite="lax",
        path="/",
    )


def clear_session_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
