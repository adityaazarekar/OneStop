"""Mark listings saved before the strict title-merge rule as unverified.

Older rows could be joined to the wrong product and still read 1.0. The old value is kept so this can be undone.
A listing is confirmed again when its page is re-opened and its title and variant match the product.

Revision ID: 008_unverify_legacy
Revises: 007_domain_reputation
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "008_unverify_legacy"
down_revision: Union[str, None] = "007_domain_reputation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("retailer_listings", sa.Column("match_confidence_pre008", sa.Float(), nullable=True))
    op.execute("UPDATE retailer_listings SET match_confidence_pre008 = match_confidence")
    op.execute("UPDATE retailer_listings SET match_confidence = 0")


def downgrade() -> None:
    op.execute("UPDATE retailer_listings SET match_confidence = match_confidence_pre008")
    op.drop_column("retailer_listings", "match_confidence_pre008")
