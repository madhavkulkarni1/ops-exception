from pathlib import Path
p = Path('backend/app/workflow/router.py')
s = p.read_text(encoding='utf-8')
old = '''@router.get("/v1/approvals", response_model=list[ApprovalTaskItem])
async def list_approvals(
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("approvals:view")),
) -> list[ApprovalTaskItem]:
    tasks = await get_approval_tasks(session, tenant_id=identity.tenant_id, limit=limit)
    return [ApprovalTaskItem(**task) for task in tasks]'''
new = '''@router.get("/v1/approvals", response_model=list[ApprovalTaskItem])
async def list_approvals(
    limit: int = Query(default=50, ge=1, le=200),
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("approvals:view")),
) -> list[ApprovalTaskItem]:
    tasks = await get_approval_tasks(
        session, tenant_id=identity.tenant_id, limit=limit, status=status_filter
    )
    return [ApprovalTaskItem(**task) for task in tasks]'''
if old not in s:
    raise SystemExit('missing1')
s = s.replace(old, new)
old2 = '''    except ValueError as exc:
        raise DomainError(
            title="Not Found",
            detail=str(exc),
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc'''
new2 = '''    except LookupError as exc:
        raise DomainError(
            title="Not Found",
            detail=str(exc),
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc
    except PermissionError as exc:
        raise DomainError(
            title="Conflict",
            detail=str(exc),
            status_code=status.HTTP_409_CONFLICT,
        ) from exc
    except ValueError as exc:
        raise DomainError(
            title="Invalid Request",
            detail=str(exc),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        ) from exc'''
if old2 not in s:
    raise SystemExit('missing2')
p.write_text(s.replace(old2, new), encoding='utf-8')
print('ok')
