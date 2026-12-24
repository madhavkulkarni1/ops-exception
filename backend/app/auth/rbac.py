from enum import Enum


class Role(str, Enum):
    ADMIN = "admin"
    ANALYST = "analyst"
    APPROVER = "approver"
    AUDITOR = "auditor"


PERMISSIONS: dict[str, frozenset[str]] = {
    Role.ADMIN.value: frozenset(
        {
            "invoices:view",
            "invoices:ingest",
            "invoices:evaluate",
            "approvals:view",
            "approvals:resolve",
            "audit:view",
            "users:manage",
        }
    ),
    Role.ANALYST.value: frozenset(
        {
            "invoices:view",
            "invoices:ingest",
            "invoices:evaluate",
            "approvals:view",
        }
    ),
    Role.APPROVER.value: frozenset(
        {
            "invoices:view",
            "approvals:view",
            "approvals:resolve",
            "audit:view",
        }
    ),
    Role.AUDITOR.value: frozenset(
        {
            "invoices:view",
            "approvals:view",
            "audit:view",
        }
    ),
}


def has_permission(role: str, permission: str) -> bool:
    return permission in PERMISSIONS.get(role, frozenset())


def permissions_for_role(role: str) -> list[str]:
    return sorted(PERMISSIONS.get(role, frozenset()))
