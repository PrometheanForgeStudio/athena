"""Linux actions that need root, as a normal user: the host password, per request."""

import contextlib
import subprocess
from pathlib import Path
from typing import Any

import pytest
from conftest import make_app, signed_in
from fake_probe import FakeProbe
from fastapi.testclient import TestClient
from test_apps import wait

from athena.files import netshare, nfs
from athena.platform.detect import detect
from athena.platform.probe import RunResult
from athena.platform.store import CapabilityStore
from athena.tunnel import get_provider, servicefiles
from athena.tunnel.cloudflare import CloudflareTunnelProvider
from athena.tunnel.ngrok import NgrokTunnelProvider
from athena.tunnel.tailscale import TailscaleTunnelProvider

PASSWORD = "host-pw-1"


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A fake sudo: only PASSWORD passes, and jobs and commands are recorded, not run."""
    seen: dict[str, Any] = {"checked": [], "jobs": []}

    def check(argv: list[str], action: str, env: dict[str, str] | None = None) -> None:
        elevation = netshare._elevation.get()
        assert elevation is not None and argv == ["true"]
        seen["checked"].append(elevation.password)
        if elevation.password != PASSWORD:
            raise netshare.ElevationDenied("That password didn't work")

    async def run_or_fail(job, argv, what, env=None, stdin=None) -> None:
        seen["jobs"].append((argv, stdin))

    monkeypatch.setattr("athena.api.elevation.run_command", check)
    monkeypatch.setattr("athena.api.containers.run_or_fail", run_or_fail)
    return seen


def _probe(**kw: Any) -> FakeProbe:
    kw.setdefault("binaries", {"apt-get": "/usr/bin/apt-get", "dockerd": "/usr/sbin/dockerd"})
    kw.setdefault("commands", {("/usr/bin/apt-get", "--version"): RunResult(0, "apt 3\n")})
    return FakeProbe(**kw)


@pytest.fixture
def client_for(tmp_path: Path):
    with contextlib.ExitStack() as stack:

        def factory(probe: FakeProbe) -> TestClient:
            store = CapabilityStore(detector=lambda: detect(probe))
            app = make_app(tmp_path, store=store)
            return signed_in(stack.enter_context(TestClient(app)))

        yield factory


def _sudo(argv: list[str]) -> list[str]:
    return ["sudo", "-S", "-k", "-p", "", *argv]


def test_starting_docker_asks_for_the_password(client_for, host: dict[str, Any]) -> None:
    client = client_for(_probe())
    caps = client.get("/api/system/capabilities").json()["capabilities"]
    containers = next(c for c in caps if c["id"] == "containers")
    assert (containers["status"], containers["elevation"]) == ("stopped", "password")

    assert client.post("/api/containers/runtime/start").status_code == 403
    res = client.post("/api/containers/runtime/start", json={"password": "nope"})
    assert res.status_code == 403 and host["jobs"] == []

    res = client.post("/api/containers/runtime/start", json={"password": PASSWORD})
    assert res.status_code == 202, res.text
    job = wait(client, res.json()["id"])
    assert host["jobs"] == [(_sudo(["systemctl", "start", "docker"]), PASSWORD + "\n")]
    # Still unreachable (the fake host), so the job says what to do instead of succeeding.
    assert job["status"] == "failed" and "sudo athena service install" in str(job)
    assert PASSWORD not in str(job)


def test_installing_a_runtime_runs_every_step_through_sudo(
    client_for, host: dict[str, Any]
) -> None:
    client = client_for(_probe())
    options = {o["id"]: o for o in client.get("/api/containers/runtime/options").json()}
    assert options["docker-engine"]["can_install"] and options["docker-engine"]["needs_password"]

    path = "/api/containers/runtime/install"
    assert client.post(path, json={"id": "docker-engine"}).status_code == 403
    res = client.post(path, json={"id": "docker-engine", "password": PASSWORD})
    assert res.status_code == 202, res.text
    job = wait(client, res.json()["id"])
    assert [argv[:5] for argv, _ in host["jobs"]] == [_sudo([])] * 2
    assert all(stdin == PASSWORD + "\n" for _, stdin in host["jobs"])
    assert PASSWORD not in str(job)


def test_wrong_passwords_share_one_throttle(client_for, host: dict[str, Any]) -> None:
    client = client_for(_probe())
    bad = {"password": "nope"}
    for path, body in (
        ("/api/containers/runtime/start", bad),
        ("/api/containers/runtime/install", {"id": "docker-engine", **bad}),
        ("/api/packages/apt/install", {"name": "jq", **bad}),
        ("/api/system/host-password/check", bad),
        ("/api/containers/runtime/start", bad),
    ):
        assert client.post(path, json=body).status_code == 403, path
    res = client.post("/api/containers/runtime/start", json={"password": PASSWORD})
    assert res.status_code == 429 and len(host["checked"]) == 5


def test_blocked_sudo_offers_no_runtime_start(client_for, host: dict[str, Any]) -> None:
    status = {"/proc/self/status": "NoNewPrivs:\t1\nCapBnd:\t0\n"}
    client = client_for(_probe(files=status))
    assert client.post("/api/containers/runtime/start").status_code == 409


def test_nfs_on_linux_needs_the_password(tmp_path: Path) -> None:
    probe = FakeProbe(binaries={"exportfs": "/usr/sbin/exportfs"})
    cap = next(c for c in detect(probe).capabilities if c.id == "shares.nfs")
    assert (cap.status, cap.elevation) == ("needs_privilege", "password")


def test_elevated_writes_make_the_folder_and_removal_uses_sudo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed first export removes the file it made, which only root can."""
    calls: list[list[str]] = []
    monkeypatch.setattr(netshare, "run_command", lambda argv, action, env=None: calls.append(argv))
    path = tmp_path / "exports.d" / "athena.exports"

    def refuse() -> None:
        raise netshare.ShareReloadFailed("no")

    elevation = netshare.Elevation("sudo", PASSWORD)
    with netshare.elevated(elevation), pytest.raises(netshare.ShareReloadFailed):
        netshare.swap_config(path, "x\n", refuse)
    assert [c[0] for c in calls] == ["mkdir", "install", "rm"]
    assert nfs.NFS_EXPORTS.name == "athena.exports"


def test_a_failed_autostart_change_fails_the_job(
    client_for, host: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(servicefiles, "needs_sudo", lambda: True)
    monkeypatch.setattr(CloudflareTunnelProvider, "service_installed", lambda self: False)
    elevations = []

    async def refused(self, job, enabled, ports=None, provider_config=None) -> None:
        elevations.append(netshare._elevation.get())
        raise RuntimeError("Couldn't run systemctl enable: no")

    monkeypatch.setattr(CloudflareTunnelProvider, "configure_service", refused)
    client = client_for(_probe())
    res = client.put("/api/tunnel/config", json={"provider": "cloudflare", "enabled": True})
    assert res.status_code == 200, res.text

    params = {"enabled": True}
    assert client.put("/api/tunnel/service", params=params).status_code == 403
    res = client.put("/api/tunnel/service", params=params, headers={"X-Host-Password": PASSWORD})
    assert res.status_code == 200, res.text
    assert wait(client, res.json()["job_id"])["status"] == "failed"
    assert elevations[0].password == PASSWORD
    # Athena's own start-on-boot uses the flag too, so a service failure leaves it alone.
    assert client.app.state.settings_file.read().system.tunnel_auto_start is True


@pytest.mark.parametrize("needed", [True, False])
def test_tunnel_status_says_whether_autostart_asks_for_the_password(
    client_for, monkeypatch: pytest.MonkeyPatch, needed: bool
) -> None:
    monkeypatch.setattr(servicefiles, "needs_sudo", lambda: needed)
    client = client_for(_probe())
    client.put("/api/tunnel/config", json={"provider": "cloudflare", "enabled": True})
    assert client.get("/api/tunnel/status").json()["service_needs_password"] is needed


@pytest.mark.parametrize("cls", [CloudflareTunnelProvider, NgrokTunnelProvider])
def test_remote_access_cant_be_turned_off_under_a_root_service(
    client_for, monkeypatch: pytest.MonkeyPatch, cls: type
) -> None:
    """Nothing here has the password to remove the unit, so the tunnel would stay public."""
    monkeypatch.setattr(servicefiles, "needs_sudo", lambda: True)
    name = cls.__name__.removesuffix("TunnelProvider").lower()
    # The instance: conftest stubs Cloudflare's there.
    monkeypatch.setattr(get_provider(f"tunnel.{name}"), "service_installed", lambda: True)
    client = client_for(_probe())
    on = {"tunnel_enabled": True, "tunnel_provider": name}
    settings = client.get("/api/settings/system").json()
    assert client.put("/api/settings/system", json={**settings, **on}).status_code == 200

    res = client.put("/api/settings/system", json={**settings, **on, "tunnel_enabled": False})
    assert res.status_code == 409 and "on boot" in res.json()["detail"]
    assert client.app.state.settings_file.read().system.tunnel_enabled is True


@pytest.mark.parametrize("cls", [TailscaleTunnelProvider, NgrokTunnelProvider])
def test_turning_autostart_off_asks_for_the_password(
    client_for, host: dict[str, Any], monkeypatch: pytest.MonkeyPatch, cls: type
) -> None:
    monkeypatch.setattr(servicefiles, "needs_sudo", lambda: True)
    if cls is NgrokTunnelProvider:
        monkeypatch.setattr(cls, "service_installed", lambda self: True)
    elevations = []

    async def record(self, job, enabled, ports=None, provider_config=None) -> None:
        elevations.append(netshare._elevation.get())

    monkeypatch.setattr(cls, "configure_service", record)
    client = client_for(_probe())
    name = cls.__name__.removesuffix("TunnelProvider").lower()
    client.put("/api/tunnel/config", json={"provider": name})
    params = {"enabled": False}
    assert client.put("/api/tunnel/service", params=params).status_code == 403
    res = client.put("/api/tunnel/service", params=params, headers={"X-Host-Password": PASSWORD})
    assert wait(client, res.json()["job_id"])["status"] == "succeeded"
    assert elevations[0].password == PASSWORD


def test_rootful_podman_is_not_offered_to_a_normal_user(client_for) -> None:
    client = client_for(_probe(binaries={"apt-get": "/usr/bin/apt-get", "podman": "/bin/podman"}))
    caps = client.get("/api/system/capabilities").json()["capabilities"]
    containers = next(c for c in caps if c["id"] == "containers")
    assert containers["actions"] == [] and "root Podman socket" in containers["detail"]
    options = {o["id"]: o for o in client.get("/api/containers/runtime/options").json()}
    assert options["podman"]["can_install"] is False
    res = client.post("/api/containers/runtime/install", json={"id": "podman"})
    assert res.status_code == 409


@pytest.mark.parametrize(
    "stderr",
    [
        "sudo: Authentication failed, try again.",
        "sudo-rs: maximum 3 incorrect authentication attempts",
    ],
)
def test_a_wrong_password_under_sudo_rs_is_recognised(
    monkeypatch: pytest.MonkeyPatch, stderr: str
) -> None:
    def run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, "", stderr)

    monkeypatch.setattr(netshare.subprocess, "run", run)
    with (
        netshare.elevated(netshare.Elevation("sudo", "x")),
        pytest.raises(netshare.ElevationDenied),
    ):
        netshare.run_command(["true"], "check")
