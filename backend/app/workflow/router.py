from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.config import settings
from app.shared.database import get_db_session
from app.shared.errors import DomainError
from app.shared.models import new_id
from app.workflow.schemas import (
    ApprovalResolveRequest,
    ApprovalResolveResponse,
    WorkflowRunRequest,
    WorkflowRunResponse,
)
from app.workflow.service import resolve_hitl_approval, run_invoice_guardrails

router = APIRouter(tags=["workflow-and-approvals"])


def get_tenant_id(x_tenant_id: str | None = Header(default=None)) -> str:
    return x_tenant_id or settings.default_tenant_id


def get_actor(x_actor_id: str | None = Header(default=None)) -> str:
    return x_actor_id or "ops_reviewer"


@router.post("/v1/workflow/invoices/evaluate", response_model=WorkflowRunResponse, status_code=status.HTTP_200_OK)
async def evaluate_invoice_workflow(
    payload: WorkflowRunRequest,
    session: AsyncSession = Depends(get_db_session),
    tenant_id: str = Depends(get_tenant_id),
    actor: str = Depends(get_actor),
) -> WorkflowRunResponse:
    try:
        result = await run_invoice_guardrails(
            session,
            tenant_id=tenant_id,
            actor=actor,
            invoice_id=payload.invoice_id,
            correlation_id=payload.correlation_id or new_id("corr"),
            bank_account=payload.bank_account,
            routing_code=payload.routing_code,
            raw_notes=payload.raw_notes,
        )
        return WorkflowRunResponse(**result)
    except ValueError as exc:
        raise DomainError(title="Not Found", detail=str(exc), status_code=404) from exc


@router.post("/v1/approvals/{task_id}/resolve", response_model=ApprovalResolveResponse, status_code=status.HTTP_200_OK)
async def resolve_approval_task(
    task_id: str,
    payload: ApprovalResolveRequest,
    session: AsyncSession = Depends(get_db_session),
    tenant_id: str = Depends(get_tenant_id),
    actor: str = Depends(get_actor),
) -> ApprovalResolveResponse:
    try:
        result = await resolve_hitl_approval(
            session,
            tenant_id=tenant_id,
            actor=actor,
            task_id=task_id,
            decision=payload.decision,
            note=payload.note,
        )
        return ApprovalResolveResponse(**result)
    except ValueError as exc:
        raise DomainError(title="Not Found", detail=str(exc), status_code=404) from exc