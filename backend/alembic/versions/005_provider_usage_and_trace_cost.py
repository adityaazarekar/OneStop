"""Add provider_usage, gstin_cache, fetch_cache; decision_traces.mode/cost_json.

Revision ID: 005_provider_usage
Revises: 004_matching_tables
Create Date: 2026-11-30 15:40:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "005_provider_usage"
down_revision: Union[str, None] = "004_matching_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("decision_traces", sa.Column("mode", sa.String(length=16), nullable=False, server_default="live"))
    op.add_column("decision_traces", sa.Column("cost_json", postgresql.JSONB(), nullable=False, server_default="{}"))
    op.create_table(
        "provider_usage",
        sa.Column("provider", sa.String(length=32), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("credits_used", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.create_table(
        "gstin_cache",
        sa.Column("gstin", sa.String(length=15), primary_key=True),
        sa.Column("response_json", postgresql.JSONB(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "fetch_cache",
        sa.Column("url_hash", sa.String(length=64), primary_key=True),
        sa.Column("url", sa.String(length=2000), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("tier_used", sa.String(length=16), nullable=True),
        sa.Column("html", sa.Text(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False, index=True),
    )


def downgrade() -> None:
    op.drop_table("fetch_cache")
    op.drop_table("gstin_cache")
    op.drop_table("provider_usage")
    op.drop_column("decision_traces", "cost_json")
    op.drop_column("decision_traces", "mode")
