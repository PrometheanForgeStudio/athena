from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlmodel import SQLModel

import athena.db.models  # noqa: F401
from athena.db import Database
from athena.db.engine import alembic_config


def test_migrations_create_the_schema(tmp_path: Path) -> None:
    db = Database(tmp_path / "athena.db")
    db.migrate()
    assert {"users", "sessions", "alembic_version"} <= set(inspect(db.engine).get_table_names())


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "athena.db")
    db.migrate()
    db.migrate()


def test_models_match_migrations(tmp_path: Path) -> None:
    """Fails when a model changes without a matching Alembic migration."""
    db = Database(tmp_path / "athena.db")
    db.migrate()
    with db.engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), SQLModel.metadata)
    assert diff == [], f"models and migrations differ; add a migration: {diff}"


def test_database_files_are_private_to_their_owner(tmp_path) -> None:
    import stat
    import sys

    import pytest

    from athena.db.engine import Database

    if sys.platform == "win32":
        pytest.skip("POSIX permissions")
    path = tmp_path / "new-data" / "athena.db"
    path.parent.mkdir()
    path.write_bytes(b"")
    path.chmod(0o644)  # a database an earlier version left world-readable
    db = Database(path)
    db.migrate()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    for extra in path.parent.glob("athena.db-*"):  # -wal, -shm
        assert stat.S_IMODE(extra.stat().st_mode) & 0o077 == 0, extra.name
    Database(tmp_path / "made" / "athena.db")
    assert stat.S_IMODE((tmp_path / "made").stat().st_mode) == 0o755


def test_private_without_chown_still_works(tmp_path, monkeypatch) -> None:
    """A missing chown (e.g. Windows) must not break startup."""
    import os
    import sys

    import pytest

    from athena.db.engine import Database, _private

    if sys.platform == "win32":
        pytest.skip("POSIX permissions")

    monkeypatch.setattr(os, "getuid", None)
    monkeypatch.setattr(os, "getgid", None)
    monkeypatch.setattr(os, "chown", None)

    path = tmp_path / "existing-data" / "athena.db"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    _private(path)
    db = Database(path)
    db.migrate()


@pytest.mark.parametrize("half_done", [False, True])
def test_a_database_with_the_first_0026_column_upgrades(tmp_path: Path, half_done: bool) -> None:
    """rc.8 to rc.16 made `tunnel_path`; `half_done`: an upgrade that already failed."""
    db = Database(tmp_path / "athena.db")
    cfg = alembic_config(db.url)
    command.upgrade(cfg, "0027")
    with db.engine.begin() as conn:
        conn.execute(text("ALTER TABLE apps RENAME COLUMN caddy_path TO tunnel_path"))
        conn.execute(
            text(
                "INSERT INTO apps (name, kind, source, tunnel_path, created_at, updated_at) "
                "VALUES ('hermes', 'compose', 'custom', '/hermes', '2026-12-20', '2026-12-20')"
            )
        )
        if half_done:
            conn.execute(
                text("ALTER TABLE apps ADD COLUMN caddy_keep_prefix BOOLEAN NOT NULL DEFAULT 0")
            )

    db.migrate()

    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM apps")).scalar() == 1
        columns = {c["name"] for c in inspect(conn).get_columns("apps")}
    assert "tunnel_path" not in columns and "caddy_port" in columns
