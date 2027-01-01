"""Auto-start service files: the token lives in a 0600 file, never in the unit/plist/argv."""

import asyncio
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from athena.files import netshare
from athena.tunnel import cloudflare, ngrok, servicefiles
from athena.tunnel.cloudflare import CloudflareTunnelProvider
from athena.tunnel.ngrok import NgrokTunnelProvider
from athena.tunnel.tailscale import TailscaleTunnelProvider

SECRET = "tok-s3cret-123"


class _Job:
    def __init__(self) -> None:
        self.lines: list[str] = []

    async def log(self, line: str) -> None:
        self.lines.append(line)


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Fake host: secrets dir and home under tmp_path, subprocess.run recorded.

    `ngrok.subprocess` is the shared `subprocess` module, so the patch is process-wide.
    Only calls from the test's own thread are recorded; any other thread (a background
    stats sampler left from an earlier test runs `powermetrics` on macOS) gets the real
    `subprocess.run`, so it neither lands in `calls` nor gets `None` back.
    """
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    monkeypatch.setattr(servicefiles, "private_dir", lambda: secrets)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(ngrok, "find_binary", lambda name: f"/bin/{name}")
    monkeypatch.setattr(cloudflare, "find_binary", lambda name: f"/bin/{name}")
    calls: list[list[str]] = []
    real_run = subprocess.run
    test_thread = threading.get_ident()

    failing: set[str] = set()

    def fake_run(cmd: list[str], **kw: Any) -> Any:
        if threading.get_ident() != test_thread and cmd[0] not in ("systemctl", "schtasks"):
            return real_run(cmd, **kw)
        calls.append(cmd)
        code = 1 if cmd[1] in failing else 0
        return subprocess.CompletedProcess(cmd, code, "", "Access is denied" if code else "")

    # Units and what's written where, without touching /etc.
    written: dict[Path, str] = {}
    monkeypatch.setattr(netshare, "write_atomic", lambda path, text: written.update({path: text}))

    unit = tmp_path / "cloudflared.service"
    monkeypatch.setattr(cloudflare, "_SYSTEMD_UNIT", unit)

    monkeypatch.setattr(ngrok.subprocess, "run", fake_run)
    monkeypatch.setattr(cloudflare.subprocess, "run", fake_run)
    return {
        "secrets": secrets,
        "home": tmp_path,
        "calls": calls,
        "mp": monkeypatch,
        "failing": failing,
        "unit": unit,
        "written": written,
    }


def test_fake_host_ignores_other_threads(host: dict[str, Any]) -> None:
    """Regression: a background thread's subprocess.run once landed in `calls` (macOS)."""
    results: list[Any] = []
    cmd = [sys.executable, "-c", "pass"]
    t = threading.Thread(target=lambda: results.append(subprocess.run(cmd)))
    t.start()
    t.join()
    assert host["calls"] == []
    assert results[0].returncode == 0


def _system(host: dict[str, Any], name: str) -> None:
    host["mp"].setattr("platform.system", lambda: name)


def _plist(host: dict[str, Any], label: str) -> str:
    path = host["home"] / "Library" / "LaunchAgents" / f"com.athena.tunnel.{label}.plist"
    return path.read_text()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_write_private_is_0600_even_over_a_loose_file(tmp_path: Path) -> None:
    path = tmp_path / "t"
    path.write_text("old")
    path.chmod(0o644)
    servicefiles.write_private(path, "new")
    assert path.read_text() == "new"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_ngrok_launchd_uses_a_private_config_not_a_placeholder(host: dict[str, Any]) -> None:
    _system(host, "Darwin")
    job = _Job()
    asyncio.run(
        NgrokTunnelProvider().configure_service(job, True, {"": 9000}, {"auth_token": SECRET})
    )
    config = host["secrets"] / "ngrok.yml"
    assert SECRET in config.read_text()
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    plist = _plist(host, "ngrok")
    assert "${" not in plist
    assert SECRET not in plist
    assert f"<string>{config}</string>" in plist
    assert "<string>9000</string>" in plist
    assert not any(SECRET in line for line in job.lines)


@pytest.mark.skipif(sys.platform == "win32", reason="systemd units hold POSIX paths")
def test_ngrok_systemd_unit_has_no_token(host: dict[str, Any]) -> None:
    _system(host, "Linux")
    asyncio.run(
        NgrokTunnelProvider().configure_service(_Job(), True, {"": 8420}, {"auth_token": SECRET})
    )
    unit = host["written"][Path("/etc/systemd/system/ngrok.service")]
    assert "${" not in unit
    assert SECRET not in unit
    assert f"ExecStart=/bin/ngrok http 8420 --config {host['secrets'] / 'ngrok.yml'}" in unit
    assert ["systemctl", "enable", "ngrok"] in host["calls"]


def test_ngrok_service_needs_a_token(host: dict[str, Any]) -> None:
    _system(host, "Darwin")
    with pytest.raises(ValueError, match="auth token"):
        asyncio.run(NgrokTunnelProvider().configure_service(_Job(), True, {"": 8420}, {}))
    assert host["calls"] == []
    assert not (host["secrets"] / "ngrok.yml").exists()


def test_ngrok_windows_task_points_at_the_config(host: dict[str, Any]) -> None:
    _system(host, "Windows")
    asyncio.run(
        NgrokTunnelProvider().configure_service(_Job(), True, {"": 8420}, {"auth_token": SECRET})
    )
    cmd = host["calls"][0]
    assert cmd[:2] == ["schtasks", "/Create"]
    tr = cmd[cmd.index("/TR") + 1]
    assert "--config" in tr
    assert SECRET not in tr
    assert "${" not in tr


def test_ngrok_disable_removes_the_token_file(host: dict[str, Any]) -> None:
    _system(host, "Darwin")
    asyncio.run(
        NgrokTunnelProvider().configure_service(_Job(), True, {"": 8420}, {"auth_token": SECRET})
    )
    asyncio.run(NgrokTunnelProvider().configure_service(_Job(), False, {"": 8420}, {}))
    assert not (host["secrets"] / "ngrok.yml").exists()
    assert host["calls"][-1][:2] == ["launchctl", "unload"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_cloudflared_named_tunnel_service_uses_a_private_token_file(host: dict[str, Any]) -> None:
    _system(host, "Darwin")
    config = {"quick_tunnel": False, "tunnel_name": "home", "api_token": SECRET}
    asyncio.run(CloudflareTunnelProvider().configure_service(_Job(), True, {"": 8420}, config))
    token = host["secrets"] / "cloudflared.token"
    assert token.read_text() == SECRET
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    plist = _plist(host, "cloudflare")
    assert "/etc/cloudflared" not in plist
    assert SECRET not in plist
    assert "<string>--token-file</string>" in plist
    assert f"<string>{token}</string>" in plist


def test_cloudflared_refuses_a_quick_tunnel_service(host: dict[str, Any]) -> None:
    _system(host, "Linux")
    for config in ({"quick_tunnel": True}, {"quick_tunnel": False, "tunnel_name": "x"}):
        with pytest.raises(ValueError, match="named tunnel"):
            asyncio.run(
                CloudflareTunnelProvider().configure_service(_Job(), True, {"": 8420}, config)
            )
    assert host["calls"] == []
    assert list(host["secrets"].iterdir()) == []


def test_cloudflared_systemd_unit_has_no_missing_config(host: dict[str, Any]) -> None:
    _system(host, "Linux")
    config = {"quick_tunnel": False, "tunnel_name": "home", "api_token": SECRET}
    asyncio.run(CloudflareTunnelProvider().configure_service(_Job(), True, {"": 8420}, config))
    unit = host["written"][host["unit"]]
    assert "/etc/cloudflared" not in unit
    assert SECRET not in unit
    assert "run --token-file" in unit


NAMED = {"quick_tunnel": False, "tunnel_name": "home", "api_token": SECRET}


def _service(enabled: bool, job: _Job | None = None) -> _Job:
    job = job or _Job()
    config = NAMED if enabled else {}
    asyncio.run(CloudflareTunnelProvider().configure_service(job, enabled, {}, config))
    return job


@pytest.mark.parametrize(("system", "verb"), [("Windows", "/Create"), ("Linux", "enable")])
def test_cloudflared_service_that_fails_says_so(
    host: dict[str, Any], system: str, verb: str
) -> None:
    _system(host, system)
    host["failing"].add(verb)
    job = _Job()
    with pytest.raises(RuntimeError, match="Access is denied"):
        _service(True, job)
    assert not any("Enabled" in line for line in job.lines)


def test_cloudflared_leaves_someone_elses_unit_alone(host: dict[str, Any]) -> None:
    _system(host, "Linux")
    host["unit"].write_text("ExecStart=/usr/bin/cloudflared tunnel run --token abc")
    job = _service(False)
    assert "isn't Athena's" in job.lines[0]
    with pytest.raises(RuntimeError, match="didn't make it"):
        _service(True)
    assert host["unit"].read_text().endswith("--token abc") and host["calls"] == []


def test_cloudflared_disable_without_a_service_does_nothing(host: dict[str, Any]) -> None:
    _system(host, "Darwin")
    host["mp"].setattr(cloudflare.sys, "platform", "darwin")
    assert "no auto-start service" in _service(False).lines[0]
    assert host["calls"] == []


def test_cloudflared_windows_disable_ends_the_running_task(host: dict[str, Any]) -> None:
    _system(host, "Windows")
    host["mp"].setattr(cloudflare.sys, "platform", "win32")
    _service(False)
    assert [c[1] for c in host["calls"]] == ["/Query", "/End", "/Delete"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX users")
@pytest.mark.parametrize("provider", [CloudflareTunnelProvider, NgrokTunnelProvider])
def test_a_tunnel_unit_of_a_normal_user_does_not_run_as_root(
    host: dict[str, Any], provider: type
) -> None:
    """The unit runs as the same user as Athena and the tunnel binary it starts."""
    _system(host, "Linux")
    host["mp"].setattr(os, "geteuid", lambda: 1000)
    host["mp"].setattr("pwd.getpwuid", lambda uid: SimpleNamespace(pw_name="alice"))
    config = {**NAMED, "auth_token": SECRET}
    asyncio.run(provider().configure_service(_Job(), True, {"": 8420}, config))
    (unit,) = host["written"].values()
    assert "User=alice" in unit


@pytest.mark.parametrize("verb", ["enable", "restart"])
def test_ngrok_service_that_fails_says_so(host: dict[str, Any], verb: str) -> None:
    _system(host, "Linux")
    host["failing"].add(verb)
    job = _Job()
    with pytest.raises(RuntimeError, match="Access is denied"):
        asyncio.run(NgrokTunnelProvider().configure_service(job, True, {}, {"auth_token": SECRET}))
    assert not any("Enabled" in line for line in job.lines)


@pytest.mark.parametrize("system", ["Linux", "Darwin", "Windows"])
def test_tailscale_autostart_takes_ports_and_reports_failure(
    host: dict[str, Any], system: str
) -> None:
    """The route passes `ports=`; the old signature took `port` and always failed."""
    _system(host, system)
    provider = TailscaleTunnelProvider()
    asyncio.run(provider.configure_service(_Job(), True, ports={"": 80}, provider_config={}))
    assert host["calls"]
    host["failing"].update({"enable", "load", "config"})
    job = _Job()
    with pytest.raises(RuntimeError if system == "Linux" else netshare.ShareReloadFailed):
        asyncio.run(provider.configure_service(job, True, ports={}, provider_config={}))
    assert job.lines == []
