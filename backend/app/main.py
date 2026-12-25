from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.auth.bootstrap import bootstrap_admin_if_configured
from app.auth.router import admin_router, auth_router
from app.b2b.router import router as b2b_router
from app.b2b.seeds import seed_b2b_reference_data
from app.ingestion.router import router as ingestion_router
from app.policy.router import router as policy_router
from app.shared.checkpoint import (
    close_checkpointer,
    initialize_checkpointer,
)
from app.shared.config import settings
from app.shared.database import SessionLocal, engine, initialize_database
from app.shared.errors import register_error_handlers
from app.workflow.router import router as workflow_router


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    await initialize_database()
    async with SessionLocal() as session:
        await seed_b2b_reference_data(session)
    await bootstrap_admin_if_configured()
    await initialize_checkpointer()

    try:
        yield
    finally:
        await close_checkpointer()
        await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(title=settings.app_name, lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "X-CSRF-Token",
            "X-Tenant-Id",
        ],
    )

    register_error_handlers(app)

    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(ingestion_router)
    app.include_router(policy_router)
    app.include_router(workflow_router)
    app.include_router(b2b_router)

    @app.get("/health/live")
    async def health_live() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/health/ready")
    async def health_ready() -> dict[str, str]:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

        return {"status": "ready"}

    return app


app = create_app()
