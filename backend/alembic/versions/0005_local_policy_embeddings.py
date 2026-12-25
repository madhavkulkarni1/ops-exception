"""Switch policy embeddings to local BGE-small vectors.

Revision ID: 0005_local_policy_embeddings
Revises: 0004_policy_rag
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0005_local_policy_embeddings"
down_revision: str | Sequence[str] | None = "0004_policy_rag"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _change_vector_dimension(dimension: int) -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    count = bind.execute(sa.text("SELECT COUNT(*) FROM policy_chunks")).scalar_one()
    if count:
        raise RuntimeError(
            "Cannot change policy embedding dimensions while policy_chunks contains rows. "
            "Re-index policy documents with the new local embedding model before retrying."
        )

    op.drop_index("ix_policy_chunks_embedding_hnsw", table_name="policy_chunks")
    op.execute(
        f"ALTER TABLE policy_chunks ALTER COLUMN embedding TYPE vector({dimension})"
    )
    op.execute(
        "CREATE INDEX ix_policy_chunks_embedding_hnsw ON policy_chunks "
        "USING hnsw (embedding vector_cosine_ops)"
    )


def upgrade() -> None:
    _change_vector_dimension(384)


def downgrade() -> None:
    _change_vector_dimension(1536)
