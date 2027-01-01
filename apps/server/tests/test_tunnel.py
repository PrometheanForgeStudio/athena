"""Tunnel API: admin-only routes and tunnel secrets encrypted at rest, never returned."""

import json
from pathlib import Path

import pytest
from conftest import make_app, signed_in
from fastapi.testclient import TestClient

from athena import system_settings
from athena.system_settings import ENCRYPTED

TOKEN = "cf-super-secret-token"
NGROK = "ngrok-super-secret-token"


@pytest.fixture(autouse=True)
def _no_host_password(monkeypatch: pytest.MonkeyPatch) -> None:
    """Auto-start asks for one on Linux when not root; that's tested in test_host_actions."""
    monkeypatch.setattr("athena.tunnel.servicefiles.needs_sudo", lambda: False)


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(make_app(tmp_path)) as c:
        yield signed_in(c)


def _stored(client: TestClient) -> dict:
    """The system section of athena.json as it is on disk."""
    path = client.app.state.settings_file.path
    return json.loads(path.read_text(encoding="utf-8"))["system"]


def _write_raw(client: TestClient, value: dict) -> None:
    """Hand-edit athena.json's system section, then restart (reload the file)."""
    settings_file = client.app.state.settings_file
    data = json.loads(settings_file.path.read_text(encoding="utf-8"))
    data["system"] = value
    settings_file.path.write_bytes(json.dumps(data).encode())
    settings_file.load()


def _demote(client: TestClient) -> None:
    with client.app.state.db.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE users SET is_admin = 0")


def test_mutating_routes_need_an_admin(client: TestClient) -> None:
    _demote(client)
    calls = [
        client.put("/api/tunnel/config", json={"provider": "ngrok"}),
        client.post("/api/tunnel/install", json={"provider": "ngrok"}),
        client.put("/api/tunnel/service", params={"enabled": True}),
        client.post("/api/tunnel/start"),
        client.post("/api/tunnel/stop"),
    ]
    for res in calls:
        assert res.status_code == 403, (res.request.url, res.text)
    # Reading the status is still fine for everyone signed in.
    assert client.get("/api/tunnel/status").status_code == 200


def test_secrets_are_encrypted_and_never_returned(client: TestClient) -> None:
    config = {"quick_tunnel": False, "tunnel_name": "home", "api_token": TOKEN}
    res = client.put("/api/tunnel/config", json={"provider": "cloudflare", "config": config})
    assert res.status_code == 200, res.text
    assert TOKEN not in res.text
    body = res.json()["settings"]
    assert body["tunnel_config"] == {"quick_tunnel": False, "tunnel_name": "home"}
    assert body["tunnel_secrets_set"] == ["api_token"]

    got = client.get("/api/settings/system")
    assert TOKEN not in got.text
    assert got.json()["tunnel_secrets_set"] == ["api_token"]
    assert "api_token" not in got.json()["tunnel_config"]

    stored = _stored(client)
    assert TOKEN not in json.dumps(stored)
    assert stored["tunnel_config"]["api_token"].startswith(ENCRYPTED)
    assert "tunnel_secrets_set" not in stored

    settings = system_settings.SystemSettings.model_validate(stored)
    box = client.app.state.secret_box
    assert system_settings.provider_config(settings, box)["api_token"] == TOKEN


def test_system_settings_put_keeps_and_encrypts_secrets(client: TestClient) -> None:
    settings = client.get("/api/settings/system").json()
    settings |= {"tunnel_provider": "ngrok", "tunnel_config": {"auth_token": NGROK}}
    res = client.put("/api/settings/system", json=settings)
    assert res.status_code == 200, res.text
    assert NGROK not in res.text
    assert res.json()["tunnel_secrets_set"] == ["auth_token"]
    assert NGROK not in json.dumps(_stored(client))

    # What the UI sends back (no secret) keeps the stored one.
    again = res.json() | {"terminal_enabled": False, "tunnel_config": {"domain": "x.dev"}}
    res = client.put("/api/settings/system", json=again)
    assert res.json()["tunnel_secrets_set"] == ["auth_token"]
    assert res.json()["tunnel_config"] == {"domain": "x.dev"}
    stored = _stored(client)["tunnel_config"]
    box = client.app.state.secret_box
    assert box.decrypt(stored["auth_token"].removeprefix(ENCRYPTED)) == NGROK

    # An explicit null clears it.
    res = client.put("/api/settings/system", json=again | {"tunnel_config": {"auth_token": None}})
    assert res.json()["tunnel_secrets_set"] == []
    assert "auth_token" not in _stored(client)["tunnel_config"]


def test_plaintext_secrets_typed_into_the_file_work(client: TestClient) -> None:
    _write_raw(
        client,
        {"tunnel_provider": "ngrok", "tunnel_config": {"auth_token": NGROK, "domain": "a.dev"}},
    )
    got = client.get("/api/settings/system")
    assert NGROK not in got.text
    assert got.json()["tunnel_secrets_set"] == ["auth_token"]

    box = client.app.state.secret_box
    settings = system_settings.load(client.app.state.settings_file)
    assert system_settings.provider_config(settings, box)["auth_token"] == NGROK

    # The next save encrypts it.
    res = client.put("/api/tunnel/config", json={"ports": {"": 9000}})
    assert res.status_code == 200, res.text
    res = client.put("/api/tunnel/config", json={"config": {"domain": "b.dev"}})
    assert res.status_code == 200, res.text
    stored = _stored(client)
    assert NGROK not in json.dumps(stored)
    assert stored["tunnel_ports"] == {"": 9000}
    assert box.decrypt(stored["tunnel_config"]["auth_token"].removeprefix(ENCRYPTED)) == NGROK


class FakeProvider:
    label = "Fake"

    def __init__(self, running: bool = False) -> None:
        self.running = running
        self.started: list = []

    def status(self):
        from athena.tunnel.base import TunnelStatus

        return TunnelStatus(running=self.running)

    async def start(self, job, config) -> str:
        self.started.append(config)
        return "https://fake.example"

    def shutdown(self) -> None:
        pass


def _boot(
    tmp_path: Path, monkeypatch, system: dict, provider: FakeProvider, wait: bool = False
) -> list:
    """Start the server (its lifespan runs the auto-start) and return the fake's starts."""
    from athena.tunnel import TUNNEL_PROVIDERS

    monkeypatch.setitem(TUNNEL_PROVIDERS, "tunnel.cloudflare", provider)
    app = make_app(tmp_path)
    settings_file = app.state.settings_file
    data = json.loads(settings_file.path.read_text(encoding="utf-8"))
    data["system"] = system
    settings_file.path.write_bytes(json.dumps(data).encode())
    settings_file.load()
    with TestClient(app) as c:
        signed_in(c)
        import time

        for _ in range(50 if wait else 0):
            if provider.started:
                break
            time.sleep(0.1)
    return provider.started


def test_tunnel_starts_at_boot_when_enabled(tmp_path: Path, monkeypatch) -> None:
    fake = FakeProvider()
    started = _boot(
        tmp_path,
        monkeypatch,
        {"tunnel_enabled": True, "tunnel_provider": "cloudflare", "tunnel_ports": {"": 9001}},
        fake,
        wait=True,
    )
    assert [c.ports for c in started] == [{"": 9001}]


@pytest.mark.parametrize(
    "system",
    [
        {"tunnel_enabled": False, "tunnel_provider": "cloudflare"},
        {"tunnel_enabled": True, "tunnel_provider": "cloudflare", "tunnel_auto_start": False},
        {"tunnel_enabled": True, "tunnel_provider": None},
        {"tunnel_enabled": True, "tunnel_provider": "nope"},
    ],
)
def test_tunnel_does_not_start_at_boot_unless_asked(tmp_path: Path, monkeypatch, system) -> None:
    from athena.tunnel import autostart

    monkeypatch.setattr(autostart, "start_job", lambda *a: pytest.fail("started"))
    assert _boot(tmp_path, monkeypatch, system, FakeProvider()) == []


def test_boot_survives_an_unreadable_secret(tmp_path: Path, monkeypatch) -> None:
    system = {
        "tunnel_enabled": True,
        "tunnel_provider": "cloudflare",
        "tunnel_config": {"api_token": ENCRYPTED + "garbage"},
    }
    assert _boot(tmp_path, monkeypatch, system, FakeProvider()) == []


def test_ngrok_is_installed_by_a_package_manager_never_downloaded(monkeypatch) -> None:
    from athena.tunnel import ngrok

    found = {"brew": "/opt/homebrew/bin/brew", "scoop": "C:/scoop/shims/scoop.cmd"}
    monkeypatch.setattr(ngrok.shutil, "which", found.get)
    assert ngrok.install_command("Darwin") == [
        "/opt/homebrew/bin/brew",
        "install",
        "--cask",
        "ngrok",
    ]
    assert ngrok.install_command("Windows") == ["C:/scoop/shims/scoop.cmd", "install", "ngrok"]
    assert ngrok.install_command("Linux") is None  # no root: nothing to run
    monkeypatch.setattr(ngrok.shutil, "which", lambda _name: None)
    assert ngrok.install_command("Darwin") is None


def test_ngrok_install_without_a_package_manager_explains_what_to_do(monkeypatch) -> None:
    import asyncio

    import pytest

    from athena.tunnel import ngrok

    monkeypatch.setattr(ngrok, "install_command", lambda: None)
    with pytest.raises(RuntimeError, match=r"ngrok\.com/download"):
        asyncio.run(ngrok.NgrokTunnelProvider().install(object()))
    assert not hasattr(ngrok, "extract_ngrok")
    assert "urlretrieve" not in Path(ngrok.__file__).read_text(encoding="utf-8")


class InstallingProvider(FakeProvider):
    """Installs by putting the binary where the fake host's detection looks."""

    def __init__(self, host: dict, fail: bool = False) -> None:
        super().__init__()
        self.host = host
        self.fail = fail

    async def install(self, job) -> None:
        self.host["installed"] = True
        if self.fail:
            raise RuntimeError("a step after the install failed")


@pytest.mark.parametrize("fail", [False, True])
def test_status_sees_a_tunnel_tool_once_its_install_finishes(
    tmp_path: Path, monkeypatch, fail: bool
) -> None:
    # The install job didn't re-run detection, so the status kept saying
    # "not_installed" until Athena restarted.
    import time

    from fake_probe import FakeProbe

    from athena.platform.detect import detect
    from athena.platform.probe import RunResult
    from athena.platform.store import CapabilityStore
    from athena.tunnel import TUNNEL_PROVIDERS

    host = {"installed": False}

    def detector():
        binaries = {"cloudflared": "/usr/local/bin/cloudflared"} if host["installed"] else {}
        version = {("/usr/local/bin/cloudflared", "version"): RunResult(0, "cloudflared 1", "")}
        return detect(FakeProbe(os="darwin", binaries=binaries, commands=version))

    monkeypatch.setitem(TUNNEL_PROVIDERS, "tunnel.cloudflare", InstallingProvider(host, fail))
    with TestClient(make_app(tmp_path, store=CapabilityStore(detector=detector))) as c:
        signed_in(c)
        _write_raw(c, {"tunnel_enabled": True, "tunnel_provider": "cloudflare"})
        before = c.get("/api/tunnel/status").json()
        assert before["capability_status"] == "not_installed"

        job_id = c.post("/api/tunnel/install", json={"provider": "cloudflare"}).json()["job_id"]
        for _ in range(100):
            job = c.get(f"/api/jobs/{job_id}").json()
            if job["status"] != "running":
                break
            time.sleep(0.05)
        assert job["status"] == ("failed" if fail else "succeeded"), job

        after = c.get("/api/tunnel/status").json()
        assert after["capability_status"] == "stopped"
        manifest = c.get("/api/system/capabilities").json()
        cap = next(x for x in manifest["capabilities"] if x["id"] == "tunnel.cloudflare")
        assert cap["status"] == "ready"


def test_tailscale_is_installed_by_a_package_manager(monkeypatch) -> None:
    from athena.tunnel import tailscale

    found = {"brew": "/opt/homebrew/bin/brew", "winget": "C:/winget.exe"}
    monkeypatch.setattr(tailscale.shutil, "which", found.get)
    # The formula, not the cask: the cask is a .pkg that asks for a sudo password.
    assert tailscale.install_command("Darwin") == ["/opt/homebrew/bin/brew", "install", "tailscale"]
    winget = tailscale.install_command("Windows")
    assert winget is not None
    assert winget[:4] == ["C:/winget.exe", "install", "--id", "Tailscale.Tailscale"]
    assert "--accept-package-agreements" in winget  # or winget waits for a "Y"
    assert tailscale.install_command("Linux") is None  # the install script instead
    monkeypatch.setattr(tailscale.shutil, "which", lambda _name: None)
    assert tailscale.install_command("Darwin") is None


def test_tailscale_install_never_runs_the_linux_script_on_macos(monkeypatch) -> None:
    # tailscale.com/install.sh supports Linux only; macOS used to run it and fail.
    import asyncio

    from athena.tunnel import tailscale

    monkeypatch.setattr(tailscale.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(tailscale, "install_command", lambda _system=None: None)
    monkeypatch.setattr(tailscale, "_fetch_script", lambda: pytest.fail("fetched install.sh"))
    with pytest.raises(RuntimeError, match=r"Homebrew.*tailscale\.com/download"):
        asyncio.run(tailscale.TailscaleTunnelProvider().install(object()))


def test_tailscale_install_on_linux_without_root_explains_what_to_do(monkeypatch) -> None:
    import asyncio

    from athena.tunnel import tailscale

    monkeypatch.setattr(tailscale.platform, "system", lambda: "Linux")
    monkeypatch.setattr(tailscale.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(tailscale, "_fetch_script", lambda: pytest.fail("fetched install.sh"))
    with pytest.raises(RuntimeError, match="needs root"):
        asyncio.run(tailscale.TailscaleTunnelProvider().install(object()))


def test_service_toggle_persists_tunnel_auto_start(client: TestClient, monkeypatch) -> None:
    """Enabling/disabling the system service saves tunnel_auto_start (it used to be lost
    when the provider's configure_service ran as a separate job)."""
    from athena.tunnel.cloudflare import CloudflareTunnelProvider

    async def fake_configure(self, job, enabled, ports=None, provider_config=None):
        await job.log("configured")

    monkeypatch.setattr(CloudflareTunnelProvider, "configure_service", fake_configure)

    config = {"quick_tunnel": False, "tunnel_name": "home", "api_token": TOKEN}
    client.put("/api/tunnel/config", json={"provider": "cloudflare", "config": config})

    res = client.put("/api/tunnel/service", params={"enabled": True})
    assert res.status_code == 200, res.text
    assert client.get("/api/settings/system").json()["tunnel_auto_start"] is True

    client.put("/api/tunnel/service", params={"enabled": False})
    assert client.get("/api/settings/system").json()["tunnel_auto_start"] is False
