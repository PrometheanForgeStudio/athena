"""Loads catalogs from disk and resolves install values."""

import logging
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any

import yaml

from athena.apps.store import InvalidComposeError, parse_compose
from athena.catalog.model import CatalogApp, EnvField, InvalidCatalogAppError, parse_app
from athena.host_user import resolve_host_user

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 256 * 1024
MAX_APP_FILES_BYTES = 2 * 1024 * 1024
MAX_APP_FILES = 40


def builtin_catalog_dir() -> Path | None:
    """The bundled catalog in the wheel, or the repo's catalog/ in development."""
    here = Path(__file__).resolve()
    for candidate in (
        here.parents[1] / "catalog_builtin",  # athena/catalog_builtin (wheel)
        here.parents[5] / "catalog",  # repo root: apps/server/src/athena/catalog/loader.py
    ):
        if (candidate / "apps").is_dir():
            return candidate
    return None


def load_app_files(folder: Path, app_id: str) -> dict[str, bytes]:
    """Read ``<folder>/files/**``: path (POSIX, relative to ``files/``) -> content.

    Symlinks are refused (an archive could point one outside the catalog), and the
    size and count limits keep a third-party catalog from filling the disk.
    """
    root = folder / "files"
    if not root.exists():
        return {}
    if root.is_symlink() or not root.is_dir():
        raise InvalidCatalogAppError(f"{app_id}: `files` must be a folder")
    files: dict[str, bytes] = {}
    total = 0
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise InvalidCatalogAppError(f"{app_id}: files/ can't contain symlinks")
        if path.is_dir():
            continue
        rel = path.relative_to(root).as_posix()
        data = path.read_bytes()
        total += len(data)
        if len(data) > MAX_FILE_BYTES:
            raise InvalidCatalogAppError(f"{app_id}: files/{rel} is larger than 256 KB")
        if total > MAX_APP_FILES_BYTES or len(files) >= MAX_APP_FILES:
            raise InvalidCatalogAppError(f"{app_id}: files/ is too large (2 MB, 40 files)")
        files[rel] = data
    return files


def load_catalog(root: Path, catalog_id: str) -> tuple[list[CatalogApp], list[str]]:
    """All valid apps in `root/apps/*/compose*.yaml`, plus error messages for invalid ones.

    Each app folder holds one or more compose files: ``compose.yaml`` is the default
    variant and each ``compose.<slug>.yaml`` sibling is another variant of the same app.
    """
    apps: list[CatalogApp] = []
    errors: list[str] = []
    by_app: dict[Path, list[Path]] = {}
    for compose_file in sorted((root / "apps").glob("*/compose*.yaml")):
        by_app.setdefault(compose_file.parent, []).append(compose_file)
    for folder, files in by_app.items():
        app_id = folder.name
        # compose.yaml is the default variant; sort it first.
        files.sort(key=lambda path: (path.name != "compose.yaml", path.name))
        docs: list[tuple[str, str, dict[str, Any]]] = []
        skipped = False
        for compose_file in files:
            try:
                text = compose_file.read_text(encoding="utf-8")
                doc = parse_compose(text)
            except (OSError, InvalidComposeError, yaml.YAMLError) as exc:
                errors.append(f"{app_id}: {exc}")
                skipped = True
                break
            docs.append((compose_file.name, text, doc))
        if skipped:
            continue
        try:
            app = parse_app(app_id, catalog_id, docs)
            app.files = load_app_files(folder, app_id)
            apps.append(app)
        except InvalidCatalogAppError as exc:
            errors.append(f"{app_id}: {exc}")
    for message in errors:
        log.warning("catalog %s: skipped %s", catalog_id, message)
    return apps, errors


# ---------------------------------------------------------------- install values


class InstallValueError(ValueError):
    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def host_timezone() -> str:
    tz = os.environ.get("TZ")
    if tz:
        return tz
    localtime = Path("/etc/localtime")
    try:
        if localtime.is_symlink():
            target = str(localtime.resolve())
            if "zoneinfo/" in target:
                return target.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return time.tzname[0] if time.tzname[0] and "/" in time.tzname[0] else "UTC"


DOCKER_SOCKET = Path("/var/run/docker.sock")


def docker_socket_gid() -> str:
    """The group that owns the Docker socket, for ``group_add`` in apps that use it.

    Only Linux has a socket whose owner matters; Docker Desktop, Colima and WSL proxy it
    and let group 0 through, so everything else gets ``0``.
    """
    if not sys.platform.startswith("linux"):
        return "0"
    try:
        return str(DOCKER_SOCKET.stat().st_gid)
    except OSError:
        return "0"


def resolve_default(field: EnvField, app_data: Path) -> str:
    """Turn a field's default (literal or @token) into a concrete value."""
    default = field.default or ""
    if default == "@timezone":
        return host_timezone()
    if default in ("@uid", "@gid"):
        # Use the real installing user so the container's PUID/PGID matches the
        # host data dir Athena chowned it to. Fall back to the process user, then
        # 1000 only when nothing resolves.
        user = resolve_host_user()
        # Windows has no uid: the lookup says -1, which no container accepts.
        if user is not None and user.uid >= 0:
            return str(user.uid if default == "@uid" else user.gid)
        getter = getattr(os, "getuid" if default == "@uid" else "getgid", None)
        uid = getter() if getter else 1000
        return str(uid if uid != 0 else 1000)
    if default == "@docker_gid":
        return docker_socket_gid()
    if default == "@app_data" or default.startswith("@app_data/"):
        sub = default.removeprefix("@app_data").lstrip("/")
        return str(app_data / sub) if sub else str(app_data)
    return default


def form_defaults(env_fields: list[EnvField], app_data: Path) -> dict[str, str]:
    return {f.key: resolve_default(f, app_data) for f in env_fields}


HEX_BYTES = {"hex16": 16, "hex32": 32}


def _is_hex(value: str, size: int) -> bool:
    return len(value) == size * 2 and all(c in "0123456789abcdefABCDEF" for c in value)


def resolve_values(
    env_fields: list[EnvField], submitted: dict[str, str], app_data: Path
) -> dict[str, str]:
    """Validate submitted install values, fill defaults and secrets. Raises InstallValueError."""
    values: dict[str, str] = {}
    errors: dict[str, str] = {}
    for field in env_fields:
        raw = submitted.get(field.key)
        value = (raw if raw is not None else resolve_default(field, app_data)).strip()
        if not value and field.generate == "secret":
            value = secrets.token_urlsafe(24)
        elif not value and field.generate in HEX_BYTES:
            value = secrets.token_hex(HEX_BYTES[field.generate])
        if not value:
            if field.required:
                errors[field.key] = "Required"
            values[field.key] = ""
            continue
        if "\n" in value or "\r" in value:
            errors[field.key] = "Must be a single line"
        elif field.generate in HEX_BYTES and not _is_hex(value, HEX_BYTES[field.generate]):
            size = HEX_BYTES[field.generate] * 2
            errors[field.key] = f"Must be {size} hexadecimal characters (or empty to generate)"
        elif field.type == "port":
            if not value.isdigit() or not 1 <= int(value) <= 65535:
                errors[field.key] = "Must be a port number between 1 and 65535"
        elif field.type == "number":
            try:
                float(value)
            except ValueError:
                errors[field.key] = "Must be a number"
        elif field.type == "boolean":
            if value.lower() not in ("true", "false"):
                errors[field.key] = "Must be true or false"
            value = value.lower()
        elif field.type == "select":
            if value not in (field.options or []):
                errors[field.key] = f"Must be one of: {', '.join(field.options or [])}"
        elif field.type == "path" and not (
            value.startswith("/") or (len(value) > 2 and value[1] == ":")
        ):
            errors[field.key] = "Must be an absolute path"
        values[field.key] = value
    if errors:
        raise InstallValueError(errors)
    return values


def env_file(values: dict[str, str]) -> str:
    """Render a compose .env file.

    Single quotes are literal in compose .env files (no `$` interpolation), so they're
    used whenever possible; values containing a single quote fall back to double
    quotes with escapes.
    """
    lines = ["# Written by Athena from the install form. Edit and redeploy to change."]
    for key, value in values.items():
        if "'" not in value:
            lines.append(f"{key}='{value}'")
        else:
            escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$")
            lines.append(f'{key}="{escaped}"')
    return "\n".join(lines) + "\n"
