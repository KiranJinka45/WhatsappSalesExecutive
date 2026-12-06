"""add admin whatsapp phones for snap-to-catalog

Revision ID: a1c3d5e7f9b2
Revises: f9b2c3d4e5a6
Create Date: 2026-12-06

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'a1c3d5e7f9b2'
down_revision: Union[str, None] = 'f9b2c3d4e5a6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    org_cols = {c["name"] for c in inspector.get_columns("organizations")}
    if "admin_whatsapp_phones" not in org_cols:
        op.add_column(
            "organizations",
            sa.Column(
                "admin_whatsapp_phones",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
        )


def downgrade() -> None:
    op.drop_column("organizations", "admin_whatsapp_phones")
