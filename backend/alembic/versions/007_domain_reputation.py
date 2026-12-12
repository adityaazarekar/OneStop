"""Add domain_reputation (learned store allow/deny list + review queue).

Revision ID: 007_domain_reputation
Revises: 006_oracle_and_catalog
Create Date: 2026-12-12 13:30:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "007_domain_reputation"
down_revision: Union[str, None] = "006_oracle_and_catalog"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "domain_reputation",
        sa.Column("domain", sa.String(length=255), primary_key=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending", index=True),
        sa.Column("decided_by", sa.String(length=32), nullable=False, server_default="detector"),
        sa.Column("detections", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_signals", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("last_url", sa.String(length=2000), nullable=False, server_default=""),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("domain_reputation")
