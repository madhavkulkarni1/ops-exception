from pydantic import BaseModel, ConfigDict, Field

from app.auth.rbac import Role

EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255, pattern=EMAIL_PATTERN)
    password: str = Field(..., min_length=1, max_length=256)
    tenant_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class UserInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str
    email: str
    tenant_id: str
    role: Role
    csrf_token: str
    permissions: list[str]


class CreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255, pattern=EMAIL_PATTERN)
    password: str = Field(..., min_length=12, max_length=128)
    role: Role


class UpdateRoleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role


class UserSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str
    email: str
    tenant_id: str
    role: Role
    is_active: bool
    created_at: str
