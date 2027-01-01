import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fake_probe import FakeProbe
from fastapi.testclient import TestClient

from athena.assistant import models_dev
from athena.config import Settings
from athena.main import create_app
from athena.platform.detect import detect
from athena.platform.store import CapabilityStore
from athena.tunnel import get_provider


@pytest.fixture(autouse=True)
def _no_models_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every app start refreshes the models.dev cache; tests never reach the internet."""

    async def empty(self: models_dev.ModelsDevService) -> dict:
        return {}

    monkeypatch.setattr(models_dev.ModelsDevService, "_fetch_models_dev", empty)


@pytest.fixture(autouse=True)
def _restore_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """`create_app` adds its data dir to PATH. Left in place, a whole run of tests passes
    Windows' 32,767-character limit and nothing can start a process any more."""
    monkeypatch.setenv("PATH", os.environ.get("PATH", os.defpath))


@pytest.fixture(autouse=True)
def _no_update_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """The update notice checks GitHub on every app start; tests never reach it."""
    monkeypatch.setenv("ATHENA_UPDATE_CHECK_URL", "")


ADMIN = {"username": "admin", "password": "correct horse battery"}


def make_app(
    tmp_path: Path,
    web_dir: Path | None = None,
    store: CapabilityStore | None = None,
    **settings_args,
):
    settings = Settings(
        data_dir=tmp_path / "data", web_dir=web_dir or tmp_path / "no-web", **settings_args
    )
    store = store or CapabilityStore(detector=lambda: detect(FakeProbe(os="darwin")))
    return create_app(settings, capability_store=store)


@pytest.fixture
def sudo_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any host password passes the API's `sudo true` check, without running sudo."""
    monkeypatch.setattr("athena.api.elevation.run_command", lambda argv, action, env=None: None)


_RUNNING: list[TestClient] = []


def running(client: TestClient) -> TestClient:
    """Start the app's lifespan and stop it when the test ends. A bare `__enter__()` leaves
    its background loops running into later tests, where they call those tests' fakes."""
    client.__enter__()
    _RUNNING.append(client)
    return client


@pytest.fixture(autouse=True)
def _stop_running_apps() -> Iterator[None]:
    yield
    while _RUNNING:
        _RUNNING.pop().__exit__(None, None, None)


def signed_in(client: TestClient) -> TestClient:
    """Create the admin (first run) and send the CSRF header on every request."""
    res = client.post("/api/auth/setup", json=ADMIN)
    assert res.status_code == 201, res.text
    client.headers["X-CSRF-Token"] = res.json()["csrf_token"]
    return client


@pytest.fixture(autouse=True)
def no_installed_tunnel_service(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turning remote access off removes the auto-start service: never the real one."""
    monkeypatch.setattr(get_provider("tunnel.cloudflare"), "service_installed", lambda: False)
