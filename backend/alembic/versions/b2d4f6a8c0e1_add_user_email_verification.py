"""Add email_verified and email_verified_at to users

Revision ID: b2d4f6a8c0e1
Revises: a1c3d5e7f9b2
Create Date: 2026-12-06 18:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b2d4f6a8c0e1'
down_revision: Union[str, Sequence[str], None] = 'a1c3d5e7f9b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if 'users' in inspector.get_table_names():
        user_cols = {c['name'] for c in inspector.get_columns('users')}
        if 'email_verified' not in user_cols:
            # Existing legacy accounts default to TRUE on column backfill; ORM sets FALSE for new local signups.
            op.add_column(
                'users',
                sa.Column('email_verified', sa.Boolean(), server_default=sa.text('true'), nullable=False),
            )
            op.alter_column('users', 'email_verified', server_default=sa.text('false'))
        if 'email_verified_at' not in user_cols:
            op.add_column(
                'users',
                sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True),
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if 'users' in inspector.get_table_names():
        user_cols = {c['name'] for c in inspector.get_columns('users')}
        if 'email_verified_at' in user_cols:
            op.drop_column('users', 'email_verified_at')
        if 'email_verified' in user_cols:
            op.drop_column('users', 'email_verified')
