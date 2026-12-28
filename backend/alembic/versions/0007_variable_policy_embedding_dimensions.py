"""Allow policy embeddings with configurable vector dimensions.

Revision ID: 0007_variable_policy_embedding_dimensions
Revises: 0006_phase2_database_integrity
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0007_variable_policy_embedding_dimensions"
down_revision: str | Sequence[str] | None = "0006_phase2_database_integrity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Keep existing vectors intact while allowing a configured model such as
    # nomic-embed-text (768 dimensions) to be indexed after re-ingestion.
    op.execute(
        "ALTER TABLE policy_chunks "
        "ALTER COLUMN embedding TYPE vector USING embedding::vector"
    )


def downgrade() -> None:
    # A downgrade to vector(384) is only safe after all rows contain 384 values.
    op.execute(
        "DO $$ BEGIN "
        "IF EXISTS (SELECT 1 FROM policy_chunks "
        "WHERE vector_dims(embedding) <> 384) THEN "
        "RAISE EXCEPTION 'Cannot downgrade: policy embeddings are not all 384-dimensional'; "
        "END IF; END $$"
    )
    op.execute(
        "ALTER TABLE policy_chunks "
        "ALTER COLUMN embedding TYPE vector(384) USING embedding::vector(384)"
    )
