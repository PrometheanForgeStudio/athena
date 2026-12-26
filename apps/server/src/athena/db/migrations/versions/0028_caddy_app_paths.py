"""Every app path under /apps/, plus per-app Caddy options

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-24
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VALID = re.compile(r"/apps/(?!(?:new|view)$)[a-z0-9][a-z0-9_-]*")


def upgrade() -> None:
    conn = op.get_bind()
    columns = {c["name"] for c in sa.inspect(conn).get_columns("apps")}
    # 0026 first made this column as `tunnel_path` (rc.8 to rc.16) and was renamed in place.
    if "caddy_path" not in columns:
        op.execute("ALTER TABLE apps RENAME COLUMN tunnel_path TO caddy_path")
    # SQLite kept what an upgrade that failed had already added.
    if "caddy_keep_prefix" not in columns:
        op.add_column(
            "apps",
            sa.Column("caddy_keep_prefix", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if "caddy_port" not in columns:
        op.add_column("apps", sa.Column("caddy_port", sa.Integer(), nullable=True))
    # Paths could be anything ("/home-assistant"); now they live under /apps/.
    rows = conn.execute(
        sa.text("SELECT id, name, caddy_path FROM apps WHERE caddy_path IS NOT NULL ORDER BY id")
    ).all()
    taken = {path for _, _, path in rows if VALID.fullmatch(path)}
    for app_id, name, path in rows:
        if VALID.fullmatch(path):
            continue
        slug = re.sub(r"[^a-z0-9_-]+", "-", path.lower().removeprefix("/apps/")).strip("-_")
        slug = (slug or name)[:50]
        n, new = 1, f"/apps/{slug}"
        while new in taken or not VALID.fullmatch(new):
            n += 1
            new = f"/apps/{slug}-{n}"
        taken.add(new)
        conn.execute(
            sa.text("UPDATE apps SET caddy_path = :path WHERE id = :id"),
            {"path": new, "id": app_id},
        )


def downgrade() -> None:
    op.drop_column("apps", "caddy_port")
    op.drop_column("apps", "caddy_keep_prefix")
