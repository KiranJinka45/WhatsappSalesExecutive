"""add upi checkout and outbox media

Revision ID: f9b2c3d4e5a6
Revises: e8a1f2b3c4d5
Create Date: 2026-12-06

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f9b2c3d4e5a6'
down_revision: Union[str, None] = 'e8a1f2b3c4d5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. Merchant UPI configuration on organizations
    org_cols = {c["name"] for c in inspector.get_columns("organizations")}
    if "upi_vpa" not in org_cols:
        op.add_column(
            "organizations",
            sa.Column("upi_vpa", sa.String(length=255), nullable=True),
        )
    if "upi_payee_name" not in org_cols:
        op.add_column(
            "organizations",
            sa.Column("upi_payee_name", sa.String(length=255), nullable=True),
        )

    # 2. Order UPI checkout & 15-minute inventory lock columns
    order_cols = {c["name"] for c in inspector.get_columns("orders")}
    order_indexes = {idx["name"] for idx in inspector.get_indexes("orders")}
    op.alter_column(
        "orders",
        "customer_phone",
        existing_type=sa.String(length=20),
        type_=sa.String(length=64),
        existing_nullable=False,
    )
    if "order_ref" not in order_cols:
        op.add_column(
            "orders",
            sa.Column("order_ref", sa.String(length=64), nullable=True),
        )
    if "ix_orders_order_ref" not in order_indexes:
        op.create_index("ix_orders_order_ref", "orders", ["order_ref"], unique=True)
    if "upi_uri" not in order_cols:
        op.add_column(
            "orders",
            sa.Column("upi_uri", sa.Text(), nullable=True),
        )
    if "qr_image_url" not in order_cols:
        op.add_column(
            "orders",
            sa.Column("qr_image_url", sa.Text(), nullable=True),
        )
    if "reservation_expires_at" not in order_cols:
        op.add_column(
            "orders",
            sa.Column("reservation_expires_at", sa.DateTime(timezone=True), nullable=True),
        )

    # 3. Outbox channel & media attachment support
    outbox_cols = {c["name"] for c in inspector.get_columns("outbound_messages")}
    op.alter_column(
        "outbound_messages",
        "recipient_phone",
        existing_type=sa.String(length=30),
        type_=sa.String(length=64),
        existing_nullable=False,
    )
    if "channel" not in outbox_cols:
        op.add_column(
            "outbound_messages",
            sa.Column(
                "channel",
                sa.String(length=20),
                nullable=False,
                server_default="whatsapp",
            ),
        )
    if "media_url" not in outbox_cols:
        op.add_column(
            "outbound_messages",
            sa.Column("media_url", sa.Text(), nullable=True),
        )


def downgrade() -> None:
    op.drop_column("outbound_messages", "media_url")
    op.drop_column("outbound_messages", "channel")
    op.alter_column(
        "outbound_messages",
        "recipient_phone",
        existing_type=sa.String(length=64),
        type_=sa.String(length=30),
        existing_nullable=False,
    )

    op.drop_column("orders", "reservation_expires_at")
    op.drop_column("orders", "qr_image_url")
    op.drop_column("orders", "upi_uri")
    op.drop_index("ix_orders_order_ref", table_name="orders")
    op.drop_column("orders", "order_ref")
    op.alter_column(
        "orders",
        "customer_phone",
        existing_type=sa.String(length=64),
        type_=sa.String(length=20),
        existing_nullable=False,
    )

    op.drop_column("organizations", "upi_payee_name")
    op.drop_column("organizations", "upi_vpa")
