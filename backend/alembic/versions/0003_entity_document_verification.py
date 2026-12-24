"""Add verification status to entity documents.

Revision ID: 0003_entity_document_verification
Revises: 0002_b2b_procurement
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_entity_document_verification"
down_revision: str | Sequence[str] | None = "0002_b2b_procurement"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Alembic's default version column is VARCHAR(32); this revision id is longer.
    # Widen it before Alembic writes the new version row on PostgreSQL.
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128)")

    with op.batch_alter_table("entity_documents") as batch:
        batch.add_column(
            sa.Column(
                "verification_status",
                sa.String(length=32),
                nullable=False,
                server_default="pending_review",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("entity_documents") as batch:
        batch.drop_column("verification_status")
