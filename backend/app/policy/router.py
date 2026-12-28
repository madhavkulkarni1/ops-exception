import logging

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Identity, require_permission
from app.policy.generation import (
    PolicyGenerationError,
    PolicyGenerationUnavailable,
    generate_policy_answer,
)
from app.policy.rag import PolicyRAGError, ingest_policy, search_policy
from app.shared.config import redact_text, settings
from app.shared.database import get_db_session
from app.shared.errors import DomainError
from app.shared.models import AuditEvent, PolicyDocument

logger = logging.getLogger("opsexception.policy_api")

router = APIRouter(prefix="/v1/policies", tags=["policy-rag"])


@router.post("/documents", status_code=status.HTTP_201_CREATED)
async def upload_policy_document(
    file: UploadFile = File(...),
    title: str = Form(..., min_length=2, max_length=255),
    version: str = Form(default="1.0", min_length=1, max_length=32),
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("policies:manage")),
) -> dict:
    try:
        content = await file.read(settings.max_upload_bytes + 1)
        result = await ingest_policy(
            session, tenant_id=identity.tenant_id, actor=identity.email,
            filename=file.filename or "policy.txt", title=title,
            version=version, content=content,
        )
        document = result.document
        session.add(AuditEvent(
            tenant_id=identity.tenant_id, actor=identity.email,
            entity_type="policy_document", entity_id=document.id,
            action="policy_document_indexed",
            detail_redacted=redact_text(
                f"title={document.title}; version={document.version}; sha256={document.sha256}"
            ),
        ))
        await session.commit()
    except PolicyRAGError as exc:
        await session.rollback()
        logger.warning(
            "Policy ingestion rejected for tenant %s, file %s: %s",
            redact_text(identity.tenant_id),
            redact_text(file.filename or "unknown"),
            redact_text(str(exc)),
        )
        raise DomainError(title="Policy ingestion failed", detail=str(exc), status_code=400) from exc
    except Exception:
        await session.rollback()
        logger.exception(
            "Unexpected policy ingestion failure for tenant %s, file %s",
            redact_text(identity.tenant_id),
            redact_text(file.filename or "unknown"),
        )
        raise
    finally:
        await file.close()
    return {
        "id": document.id, "title": document.title, "version": document.version,
        "filename": document.original_filename, "status": document.status,
        "created_at": document.created_at.isoformat(),
        "extracted_chars": result.extracted_chars,
        "section_count": result.section_count,
        "chunk_count": result.chunk_count,
        "embedding_model": result.embedding_model,
        "embedding_dimensions": result.embedding_dimensions,
    }


@router.post("/documents/{document_id}/reindex")
async def reindex_policy_document(
    document_id: str,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("policies:manage")),
) -> dict:
    """Rebuild an existing policy's extraction, chunks and embeddings in place."""
    document = await session.scalar(select(PolicyDocument).where(
        PolicyDocument.id == document_id,
        PolicyDocument.tenant_id == identity.tenant_id,
    ))
    if document is None:
        raise DomainError(title="Policy document not found", detail="The policy document does not exist.", status_code=404)
    try:
        content = await file.read(settings.max_upload_bytes + 1)
        result = await ingest_policy(
            session,
            tenant_id=identity.tenant_id,
            actor=identity.email,
            filename=file.filename or document.original_filename,
            title=document.title,
            version=document.version,
            content=content,
            reindex_document_id=document.id,
        )
        session.add(AuditEvent(
            tenant_id=identity.tenant_id,
            actor=identity.email,
            entity_type="policy_document",
            entity_id=document.id,
            action="policy_document_reindexed",
            detail_redacted=redact_text(
                f"title={document.title}; version={document.version}; sha256={document.sha256}"
            ),
        ))
        await session.commit()
    except PolicyRAGError as exc:
        await session.rollback()
        raise DomainError(title="Policy re-indexing failed", detail=str(exc), status_code=400) from exc
    except Exception:
        await session.rollback()
        logger.exception("Unexpected policy re-indexing failure for tenant %s", redact_text(identity.tenant_id))
        raise
    finally:
        await file.close()
    return {
        "id": result.document.id,
        "title": result.document.title,
        "version": result.document.version,
        "filename": result.document.original_filename,
        "status": result.document.status,
        "created_at": result.document.created_at.isoformat(),
        "extracted_chars": result.extracted_chars,
        "section_count": result.section_count,
        "chunk_count": result.chunk_count,
        "embedding_model": result.embedding_model,
        "embedding_dimensions": result.embedding_dimensions,
    }


@router.get("/documents")
async def list_policy_documents(
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("policies:view")),
) -> list[dict]:
    docs = (await session.scalars(select(PolicyDocument).where(
        PolicyDocument.tenant_id == identity.tenant_id
    ).order_by(PolicyDocument.created_at.desc()))).all()
    return [{
        "id": doc.id, "title": doc.title, "version": doc.version,
        "filename": doc.original_filename, "status": doc.status,
        "created_at": doc.created_at.isoformat(),
    } for doc in docs]


@router.get("/search")
async def search_policy_documents(
    q: str = Query(min_length=2, max_length=1000),
    limit: int = Query(default=5, ge=1, le=10),
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("policies:view")),
) -> dict:
    try:
        results = await search_policy(
            session, tenant_id=identity.tenant_id, query=q, limit=limit
        )
    except PolicyRAGError as exc:
        await session.rollback()
        logger.warning(
            "Policy search failed for tenant %s: %s",
            redact_text(identity.tenant_id),
            redact_text(str(exc)),
        )
        raise DomainError(title="Policy search failed", detail=str(exc), status_code=400) from exc
    except Exception:
        await session.rollback()
        logger.exception("Unexpected policy search failure for tenant %s", redact_text(identity.tenant_id))
        raise
    return {
        "query": q,
        "results": results,
        "insufficient_evidence": not results,
        "embedding_model": settings.policy_embedding_model,
        "embedding_dimensions": settings.policy_embedding_dimensions,
    }



class PolicyAskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=1000)


@router.post("/ask")
async def ask_policy_question(
    payload: PolicyAskRequest,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("policies:view")),
) -> dict:
    """Answer a natural-language policy question using retrieved tenant evidence."""
    try:
        evidence = await search_policy(
            session,
            tenant_id=identity.tenant_id,
            query=payload.question,
            limit=8,
        )
        answer = generate_policy_answer(payload.question.strip(), evidence)
    except PolicyRAGError as exc:
        await session.rollback()
        logger.warning(
            "Policy question retrieval failed for tenant %s: %s",
            redact_text(identity.tenant_id),
            redact_text(str(exc)),
        )
        raise DomainError(title="Policy retrieval failed", detail=str(exc), status_code=400) from exc
    except PolicyGenerationUnavailable as exc:
        raise DomainError(
            title="Policy answer generation unavailable",
            detail=str(exc),
            status_code=503,
        ) from exc
    except PolicyGenerationError as exc:
        logger.warning(
            "Policy answer generation failed for tenant %s: %s",
            redact_text(identity.tenant_id),
            redact_text(str(exc)),
        )
        raise DomainError(
            title="Policy answer generation failed",
            detail=str(exc),
            status_code=502,
        ) from exc

    return {
        "question": payload.question.strip(),
        **answer,
    }
