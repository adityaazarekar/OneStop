"""Drop the made-up default pincode from the catalog tables.

Old rows keep their value. Nothing marks a stored pincode as confirmed: confirmation is worked out
in the extension from the pincode the store page shows.

Revision ID: 009_no_default_pincode
Revises: 008_unverify_legacy
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "009_no_default_pincode"
down_revision: Union[str, None] = "008_unverify_legacy"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = ("catalog_products", "catalog_price_observations")


def upgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            batch.alter_column("pincode", existing_type=sa.String(length=16), nullable=True, server_default=None)


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"UPDATE {table} SET pincode = '' WHERE pincode IS NULL")
        with op.batch_alter_table(table) as batch:
            batch.alter_column("pincode", existing_type=sa.String(length=16), nullable=False)
