"""Samba users Athena manages, and which of them may open each SMB share

Revision ID: 0032
Revises: 0031
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "smb_users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("username", sqlmodel.sql.sqltypes.AutoString(length=32), nullable=False),
        sa.Column("created_account", sa.Boolean(), nullable=False),
        sa.Column("created_entry", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(op.f("ix_smb_users_username"), "smb_users", ["username"], unique=True)
    op.add_column(
        "smb_shares",
        sa.Column(
            "users",
            sqlmodel.sql.sqltypes.AutoString(length=1024),
            nullable=False,
            server_default="",
        ),
    )


def downgrade() -> None:
    op.drop_column("smb_shares", "users")
    op.drop_index(op.f("ix_smb_users_username"), table_name="smb_users")
    op.drop_table("smb_users")
