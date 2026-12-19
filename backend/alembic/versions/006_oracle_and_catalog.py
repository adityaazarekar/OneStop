"""Add oracle_checks, catalog_products, and catalog_price_observations tables (Steps 4 & 7).

Revision ID: 006_oracle_and_catalog
Revises: 005_provider_usage
Create Date: 2026-11-30 22:08:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "006_oracle_and_catalog"
down_revision: Union[str, None] = "005_provider_usage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "oracle_checks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("url", sa.String(length=2000), nullable=False),
        sa.Column("store", sa.String(length=64), nullable=False, index=True),
        sa.Column("ext_price", sa.Numeric(12, 2), nullable=False),
        sa.Column("server_price", sa.Numeric(12, 2), nullable=True),
        sa.Column("agree", sa.Boolean(), nullable=False, index=True),
        sa.Column("tier_used", sa.String(length=64), nullable=True),
        sa.Column("snapshot_path", sa.String(length=1000), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False, index=True),
    )
    op.create_table(
        "catalog_products",
        sa.Column("url_hash", sa.String(length=64), primary_key=True),
        sa.Column("url", sa.String(length=2000), nullable=False),
        sa.Column("store", sa.String(length=64), nullable=False, index=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("pincode", sa.String(length=16), nullable=False, server_default="411001"),
        sa.Column("lookup_count", sa.Integer(), nullable=False, server_default="1", index=True),
        sa.Column("last_refreshed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "catalog_price_observations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("url_hash", sa.String(length=64), nullable=False, index=True),
        sa.Column("url", sa.String(length=2000), nullable=False),
        sa.Column("store", sa.String(length=64), nullable=False, index=True),
        sa.Column("price", sa.Numeric(12, 2), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False, server_default="INR"),
        sa.Column("pincode", sa.String(length=16), nullable=False, server_default="411001"),
        sa.Column("seller", sa.String(length=256), nullable=True),
        sa.Column("condition", sa.String(length=32), nullable=False, server_default="new"),
        sa.Column("selected_variant_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("source_family", sa.String(length=32), nullable=False),
        sa.Column("method", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False, index=True),
    )


def downgrade() -> None:
    op.drop_table("catalog_price_observations")
    op.drop_table("catalog_products")
    op.drop_table("oracle_checks")
