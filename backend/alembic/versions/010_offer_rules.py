"""Offer rules that a person approves. The old bank_offer_rules table stays, and is no longer counted.

Revision ID: 010_offer_rules
Revises: 009_no_default_pincode
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "010_offer_rules"
down_revision: Union[str, None] = "009_no_default_pincode"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "offer_rules",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="draft"),
        sa.Column("valid_to", sa.Date(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("page_text", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_offer_rules_status", "offer_rules", ["status"])


def downgrade() -> None:
    op.drop_table("offer_rules")
