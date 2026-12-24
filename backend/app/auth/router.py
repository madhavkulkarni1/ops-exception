import hmac

from fastapi import APIRouter, Depends, Header, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Identity, get_current_identity, require_permission
from app.auth.rbac import Role, permissions_for_role
from app.auth.schemas import (
    CreateUserRequest,
    LoginRequest,
    UpdateRoleRequest,
    UserInfo,
    UserSummary,
)
from app.auth.security import (
    REFRESH_COOKIE,
    SESSION_COOKIE,
    clear_session_cookies,
    create_session_token,
    set_session_cookies,
)
from app.auth.service import (
    RefreshForbiddenError,
    RefreshReuseError,
    authenticate_and_create_session,
    create_tenant_user,
    find_session_for_logout,
    list_tenant_users,
    revoke_session_and_tokens,
    rotate_refresh_session,
    update_tenant_user_role,
)
from app.shared.database import get_db_session
from app.shared.errors import DomainError

auth_router = APIRouter(prefix="/v1/auth", tags=["auth"])
admin_router = APIRouter(prefix="/v1/admin", tags=["admin"])


def _user_info(identity: Identity) -> UserInfo:
    return UserInfo(
        user_id=identity.user_id,
        email=identity.email,
        tenant_id=identity.tenant_id,
        role=identity.role,
        csrf_token=identity.csrf_token,
        permissions=permissions_for_role(identity.role.value),
    )


@auth_router.post("/login", response_model=UserInfo, status_code=status.HTTP_200_OK)
async def login(
    payload: LoginRequest,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
) -> UserInfo:
    try:
        user, membership, db_session, raw_refresh = await authenticate_and_create_session(
            session,
            email=payload.email,
            password=payload.password,
            tenant_id=payload.tenant_id,
        )
    except ValueError as exc:
        raise DomainError(title="Unauthorized", detail=str(exc), status_code=401) from exc

    token, _ = create_session_token(
        session_id=db_session.id,
        user_id=user.id,
        tenant_id=membership.tenant_id,
    )
    set_session_cookies(
        response,
        token=token,
        refresh_token=raw_refresh,
        csrf_token=db_session.csrf_token,
    )

    identity = Identity(
        user_id=user.id,
        email=user.email,
        tenant_id=membership.tenant_id,
        role=Role(membership.role),
        session_id=db_session.id,
        csrf_token=db_session.csrf_token,
    )
    return _user_info(identity)


@auth_router.post("/refresh", response_model=UserInfo, status_code=status.HTTP_200_OK)
async def refresh_session(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
    x_csrf_token: str | None = Header(default=None),
) -> UserInfo:
    raw_refresh = request.cookies.get(REFRESH_COOKIE)
    if not raw_refresh:
        raise DomainError(title="Unauthorized", detail="Refresh session is missing.", status_code=401)

    try:
        user, membership, db_session, new_raw_refresh = await rotate_refresh_session(
            session,
            raw_refresh_token=raw_refresh,
            csrf_token=x_csrf_token,
        )
    except RefreshForbiddenError as exc:
        raise DomainError(title="Forbidden", detail=str(exc), status_code=403) from exc
    except RefreshReuseError as exc:
        raise DomainError(
            title="Unauthorized",
            detail="Refresh token is invalid or was already used.",
            status_code=401,
        ) from exc

    token, _ = create_session_token(
        session_id=db_session.id,
        user_id=user.id,
        tenant_id=db_session.tenant_id,
    )
    set_session_cookies(
        response,
        token=token,
        refresh_token=new_raw_refresh,
        csrf_token=db_session.csrf_token,
    )
    identity = Identity(
        user_id=user.id,
        email=user.email,
        tenant_id=db_session.tenant_id,
        role=Role(membership.role),
        session_id=db_session.id,
        csrf_token=db_session.csrf_token,
    )
    return _user_info(identity)


@auth_router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
    x_csrf_token: str | None = Header(default=None),
) -> Response:
    db_session = await find_session_for_logout(
        session,
        refresh_token=request.cookies.get(REFRESH_COOKIE),
        access_token=request.cookies.get(SESSION_COOKIE),
    )
    if db_session is None:
        clear_session_cookies(response)
        response.status_code = status.HTTP_204_NO_CONTENT
        return response

    if not x_csrf_token or not hmac.compare_digest(x_csrf_token, db_session.csrf_token):
        raise DomainError(title="Forbidden", detail="CSRF token missing or invalid.", status_code=403)

    await revoke_session_and_tokens(session, db_session=db_session)
    clear_session_cookies(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@auth_router.get("/me", response_model=UserInfo, status_code=status.HTTP_200_OK)
async def current_user(identity: Identity = Depends(get_current_identity)) -> UserInfo:
    return _user_info(identity)


@admin_router.get("/users", response_model=list[UserSummary], status_code=status.HTTP_200_OK)
async def list_users(
    identity: Identity = Depends(require_permission("users:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> list[UserSummary]:
    rows = await list_tenant_users(session, tenant_id=identity.tenant_id)
    return [
        UserSummary(
            user_id=user.id,
            email=user.email,
            tenant_id=membership.tenant_id,
            role=membership.role,
            is_active=user.is_active,
            created_at=user.created_at.isoformat(),
        )
        for user, membership in rows
    ]


@admin_router.post("/users", response_model=UserSummary, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: CreateUserRequest,
    identity: Identity = Depends(require_permission("users:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> UserSummary:
    try:
        user, membership = await create_tenant_user(
            session,
            tenant_id=identity.tenant_id,
            email=payload.email,
            password=payload.password,
            role=payload.role,
            actor=identity.email,
        )
    except ValueError as exc:
        raise DomainError(title="Conflict", detail=str(exc), status_code=409) from exc
    return UserSummary(
        user_id=user.id,
        email=user.email,
        tenant_id=membership.tenant_id,
        role=membership.role,
        is_active=user.is_active,
        created_at=user.created_at.isoformat(),
    )


@admin_router.patch("/users/{user_id}/role", response_model=UserSummary, status_code=status.HTTP_200_OK)
async def update_user_role(
    user_id: str,
    payload: UpdateRoleRequest,
    identity: Identity = Depends(require_permission("users:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> UserSummary:
    try:
        user, membership = await update_tenant_user_role(
            session,
            tenant_id=identity.tenant_id,
            target_user_id=user_id,
            role=payload.role,
            actor=identity.email,
            actor_user_id=identity.user_id,
        )
    except ValueError as exc:
        message = str(exc)
        if "not found" in message.lower():
            raise DomainError(title="Not Found", detail=message, status_code=404) from exc
        raise DomainError(title="Bad Request", detail=message, status_code=400) from exc
    return UserSummary(
        user_id=user.id,
        email=user.email,
        tenant_id=membership.tenant_id,
        role=membership.role,
        is_active=user.is_active,
        created_at=user.created_at.isoformat(),
    )
