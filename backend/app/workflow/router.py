from decimal import Decimal

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Identity, require_permission
from app.shared.database import get_db_session
from app.shared.errors import DomainError
from app.shared.models import new_id
from app.workflow.exceptions import (
    get_exception_detail,
    get_investigation_history,
    list_exceptions,
)
from app.workflow.schemas import (
    ApprovalResolveRequest,
    ApprovalResolveResponse,
    ApprovalTaskItem,
    ExceptionDetailResponse,
    ExceptionQueueResponse,
    InvestigationHistoryResponse,
    InvestigationRunRequest,
    InvestigationRunResponse,
    WorkflowRunRequest,
    WorkflowRunResponse,
)
from app.workflow.service import (
    get_approval_tasks,
    rerun_exception_investigation,
    resolve_hitl_approval,
    run_invoice_guardrails,
)

router = APIRouter(tags=["workflow-and-approvals"])


@router.get("/v1/exceptions", response_model=ExceptionQueueResponse)
async def exception_queue(
    search: str = Query(default="", max_length=128),
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
    vendor: str | None = Query(default=None, max_length=200),
    amount_min: Decimal | None = Query(default=None, ge=0),
    amount_max: Decimal | None = Query(default=None, ge=0),
    exception_type: str | None = Query(default=None, max_length=64),
    sort_by: str = Query(default="created_at", pattern="^(created_at|invoice_number|vendor_name|amount|status)$"),
    sort_order: str = Query(default="desc", pattern="^(asc|desc)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("invoices:view")),
) -> ExceptionQueueResponse:
    result = await list_exceptions(
        session,
        tenant_id=identity.tenant_id,
        search=search,
        status=status_filter,
        vendor=vendor,
        amount_min=amount_min,
        amount_max=amount_max,
        exception_type=exception_type,
        sort_by=sort_by,  # type: ignore[arg-type]
        sort_order=sort_order,  # type: ignore[arg-type]
        page=page,
        page_size=page_size,
    )
    return ExceptionQueueResponse(**result)


@router.get("/v1/exceptions/{invoice_id}", response_model=ExceptionDetailResponse)
async def exception_detail(
    invoice_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("invoices:view")),
) -> ExceptionDetailResponse:
    result = await get_exception_detail(session, tenant_id=identity.tenant_id, invoice_id=invoice_id)
    if result is None:
        raise DomainError(title="Not Found", detail="Exception not found.", status_code=404)
    return ExceptionDetailResponse(**result)


@router.get(
    "/v1/exceptions/{invoice_id}/investigations",
    response_model=InvestigationHistoryResponse,
    status_code=status.HTTP_200_OK,
)
async def exception_investigation_history(
    invoice_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("invoices:view")),
) -> InvestigationHistoryResponse:
    result = await get_investigation_history(
        session, tenant_id=identity.tenant_id, invoice_id=invoice_id
    )
    if result is None:
        raise DomainError(title="Not Found", detail="Exception not found.", status_code=404)
    return InvestigationHistoryResponse(**result)


@router.post(
    "/v1/exceptions/{invoice_id}/investigations",
    response_model=InvestigationRunResponse,
    status_code=status.HTTP_200_OK,
)
async def rerun_exception_investigation_endpoint(
    invoice_id: str,
    payload: InvestigationRunRequest | None = None,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("invoices:evaluate")),
) -> InvestigationRunResponse:
    try:
        snapshot = await rerun_exception_investigation(
            session,
            tenant_id=identity.tenant_id,
            actor=identity.email,
            invoice_id=invoice_id,
            correlation_id=(payload.correlation_id if payload else None) or new_id("corr"),
        )
        return InvestigationRunResponse(investigation=snapshot)
    except ValueError as exc:
        raise DomainError(title="Not Found", detail=str(exc), status_code=404) from exc


@router.post("/v1/workflow/invoices/evaluate", response_model=WorkflowRunResponse, status_code=status.HTTP_200_OK)
async def evaluate_invoice_workflow(
    payload: WorkflowRunRequest,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("invoices:evaluate")),
) -> WorkflowRunResponse:
    try:
        result = await run_invoice_guardrails(
            session,
            tenant_id=identity.tenant_id,
            actor=identity.email,
            invoice_id=payload.invoice_id,
            correlation_id=payload.correlation_id or new_id("corr"),
            bank_account=payload.bank_account,
            routing_code=payload.routing_code,
            raw_notes=payload.raw_notes,
        )
        return WorkflowRunResponse(**result)
    except ValueError as exc:
        raise DomainError(title="Not Found", detail=str(exc), status_code=404) from exc


@router.get("/v1/approvals", response_model=list[ApprovalTaskItem], status_code=status.HTTP_200_OK)
async def list_approval_tasks(
    limit: int = Query(default=50, ge=1, le=200),
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("approvals:view")),
) -> list[ApprovalTaskItem]:
    tasks = await get_approval_tasks(
        session, tenant_id=identity.tenant_id, limit=limit, status=status_filter
    )
    return [ApprovalTaskItem(**t) for t in tasks]


@router.post("/v1/approvals/{task_id}/resolve", response_model=ApprovalResolveResponse, status_code=status.HTTP_200_OK)
async def resolve_approval_task(
    task_id: str,
    payload: ApprovalResolveRequest,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("approvals:resolve")),
) -> ApprovalResolveResponse:
    try:
        result = await resolve_hitl_approval(
            session,
            tenant_id=identity.tenant_id,
            actor=identity.email,
            task_id=task_id,
            decision=payload.decision,
            note=payload.note,
        )
        return ApprovalResolveResponse(**result)
    except LookupError as exc:
        raise DomainError(title="Not Found", detail=str(exc), status_code=404) from exc
    except PermissionError as exc:
        raise DomainError(title="Conflict", detail=str(exc), status_code=409) from exc
    except ValueError as exc:
        raise DomainError(title="Invalid Request", detail=str(exc), status_code=422) from exc
