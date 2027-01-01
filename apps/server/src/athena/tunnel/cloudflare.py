"""Cloudflare Tunnel provider implementation."""

import asyncio
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from athena.files import netshare
from athena.tunnel import servicefiles, verify
from athena.tunnel.base import TunnelConfig, TunnelProvider, TunnelStatus
from athena.tunnel.process import TunnelProcess, find_binary

log = logging.getLogger(__name__)

_ARCH_ALIASES = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "armv7l": "arm",
    "armv6l": "arm",
    "i386": "386",
    "i686": "386",
    "x86": "386",
}


def release_asset(system: str, machine: str) -> str:
    """Name of the cloudflared release asset for this OS and CPU.

    Linux and Windows releases are bare binaries; only macOS ships a .tgz.
    Windows has no arm64 build, so Windows on ARM runs the amd64 one
    under emulation.
    """
    arch = _ARCH_ALIASES.get(machine.lower())
    system = system.lower()
    if system == "linux" and arch in ("amd64", "arm64", "arm", "386"):
        return f"cloudflared-linux-{arch}"
    if system == "darwin" and arch in ("amd64", "arm64"):
        return f"cloudflared-darwin-{arch}.tgz"
    if system == "windows" and arch in ("amd64", "arm64", "386"):
        return f"cloudflared-windows-{'amd64' if arch == 'arm64' else arch}.exe"
    raise ValueError(f"cloudflared has no release for {system} on {machine}")


_QUICK_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
_CONNECTED = re.compile(r"Registered tunnel connection")
_START_TIMEOUT = 60.0

_SYSTEMD_UNIT = Path("/etc/systemd/system/cloudflared.service")
"""`cloudflared service install` uses this name too: only one with Athena's token file
in it is Athena's."""
_TOKEN_FILE = "cloudflared.token"
_WINDOWS_TASK = "Athena Cloudflare Tunnel"


def _run(argv: list[str]) -> None:
    """Run a service manager command. Raises `RuntimeError` with what it said."""
    result = subprocess.run(argv, capture_output=True, text=True)
    if result.returncode != 0:
        said = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"`{' '.join(argv[:2])}` failed: {said or result.returncode}")


def _plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / "com.athena.tunnel.cloudflare.plist"


def _foreign_unit() -> bool:
    """Whether there's a cloudflared unit that Athena didn't write."""
    try:
        return _SYSTEMD_UNIT.exists() and _TOKEN_FILE not in _SYSTEMD_UNIT.read_text()
    except OSError:
        return True


def _cloudflared_running() -> bool:
    """Whether any `cloudflared tunnel` process runs (e.g. from the auto-start service)."""
    if sys.platform == "win32":
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq cloudflared.exe", "/NH"],
            capture_output=True,
            text=True,
        )
        return "cloudflared.exe" in result.stdout
    result = subprocess.run(["pgrep", "-f", "cloudflared tunnel"], capture_output=True)
    return result.returncode == 0


class CloudflareTunnelProvider(TunnelProvider):
    """Cloudflare Tunnel provider supporting both named and quick tunnels."""

    @property
    def capability_id(self) -> str:
        return "tunnel.cloudflare"

    @property
    def label(self) -> str:
        return "Cloudflare Tunnel"

    def __init__(self) -> None:
        self._processes: list[TunnelProcess] = []
        self._urls: dict[str, str] = {}

    def _default_port(self, ports: dict[str, int]) -> int:
        """Local port for the default (empty) hostname: Athena's port, 80 when unset."""
        for port in ports.values():
            return port
        return 80

    async def start(self, job: Any, config: TunnelConfig) -> str:
        """Run one cloudflared per mapped port and wait until each reports its URL.

        A quick tunnel (`--url`) needs no account and prints a random
        trycloudflare.com URL per process. A named tunnel runs with the tunnel token
        from the Cloudflare dashboard (passed in `TUNNEL_TOKEN`, not argv, so `ps`
        can't see it); its routes are set up in the dashboard, so the URL is the
        configured domain (one process serves all mapped hostnames).
        """
        if any(p.alive for p in self._processes):
            raise RuntimeError("The tunnel is already running; stop it first")
        provider_config = config.provider_config or {}
        quick_tunnel = provider_config.get("quick_tunnel", True)
        tunnel_name = provider_config.get("tunnel_name")
        domain = provider_config.get("domain")
        api_token = provider_config.get("api_token")

        binary = find_binary("cloudflared")
        if binary is None:
            raise RuntimeError("cloudflared isn't installed")

        self._urls = {}
        ports = dict(config.ports or {})
        if not ports:
            ports = {"": self._default_port(ports)}

        if quick_tunnel:
            # One `cloudflared tunnel --url` process per mapped port: each prints its
            # own trycloudflare.com URL, keyed by its public hostname.
            for hostname, port in ports.items():
                env = os.environ.copy()
                argv = [
                    binary,
                    "tunnel",
                    "--no-autoupdate",
                    "--url",
                    f"http://localhost:{port}",
                ]
                await job.log(f"Starting cloudflared for http://localhost:{port}")
                process = TunnelProcess(argv, env, _QUICK_URL)
                match = await process.wait_ready(_START_TIMEOUT)
                self._processes.append(process)
                self._urls[hostname] = match.group(0)
        else:
            if not api_token:
                raise ValueError("A named tunnel needs its tunnel token")
            if not tunnel_name:
                raise ValueError("Tunnel name required for named tunnel")
            env = os.environ.copy()
            env["TUNNEL_TOKEN"] = api_token
            argv = [binary, "tunnel", "--no-autoupdate", "run"]
            await job.log(f"Starting cloudflared named tunnel '{tunnel_name}'")
            process = TunnelProcess(argv, env, _CONNECTED)
            await process.wait_ready(_START_TIMEOUT)
            self._processes.append(process)
            url = f"https://{domain or f'{tunnel_name}.cfargotunnel.com'}"
            for hostname in ports:
                self._urls[hostname] = url

        return self.primary_url()

    def primary_url(self) -> str | None:
        """The primary public URL: the default-hostname one, else the first."""
        if "" in self._urls:
            return self._urls[""]
        return next(iter(self._urls.values()), None)

    async def stop(self, job: Any) -> None:
        """Stop every cloudflared Athena started."""
        any_alive = False
        for process in self._processes:
            if process.alive:
                any_alive = True
                await asyncio.to_thread(process.stop)
        self._processes = []
        self._urls = {}
        if not any_alive:
            if _cloudflared_running():
                raise RuntimeError(
                    "cloudflared is running but Athena didn't start it "
                    "(an auto-start service or another program); stop it there"
                )
            await job.log("The tunnel wasn't running")
            return

    def shutdown(self) -> None:
        for process in self._processes:
            process.stop()
        self._processes = []
        self._urls = {}

    def status(self) -> TunnelStatus:
        """Check cloudflared tunnel status."""
        alive = [p for p in self._processes if p.alive]
        if alive:
            return TunnelStatus(
                running=True,
                public_url=self.primary_url(),
                public_urls=self._urls,
                provider="cloudflare",
                detail="Cloudflare Tunnel running",
            )
        try:
            running = _cloudflared_running()
        except Exception as e:
            return TunnelStatus(
                running=False,
                provider="cloudflare",
                detail=f"Status check failed: {e}",
            )
        if running:
            detail = "cloudflared is running outside Athena"
        elif self._processes:
            last = self._processes[-1]
            detail = f"cloudflared exited (code {last.proc.returncode})"
        else:
            detail = "Not running"
        return TunnelStatus(running=False, provider="cloudflare", detail=detail)

    def get_config_schema(self) -> dict:
        """Return JSON schema for Cloudflare Tunnel configuration."""
        return {
            "type": "object",
            "properties": {
                "quick_tunnel": {
                    "type": "boolean",
                    "title": "Quick Tunnel (trycloudflare.com)",
                    "description": "Use ephemeral trycloudflare.com URL (no auth needed)",
                    "default": True,
                },
                "api_token": {
                    "type": "string",
                    "title": "Tunnel token",
                    "description": (
                        "The token Cloudflare shows for the tunnel (required for named tunnels)"
                    ),
                    "format": "password",
                },
                "tunnel_name": {
                    "type": "string",
                    "title": "Tunnel Name",
                    "description": "Name of the named tunnel (required for named tunnels)",
                },
                "domain": {
                    "type": "string",
                    "title": "Custom Domain",
                    "description": "Custom domain for the tunnel (optional, requires DNS setup)",
                },
            },
            "required": [],
        }

    async def install(self, job: Any) -> None:
        """Download and install cloudflared."""
        import platform
        import tempfile

        system = platform.system().lower()
        filename = release_asset(system, platform.machine())

        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir_path = Path(tmpdir)
            download_path = tmpdir_path / filename

            await job.log(f"Downloading {filename} from the latest cloudflared release")
            # Verified against the SHA-256 GitHub records for the asset.
            url = await asyncio.to_thread(
                verify.download_verified, "cloudflare/cloudflared", filename, download_path
            )
            await job.log(f"Downloaded {url} and checked its SHA-256")

            if filename.endswith(".tgz"):
                import tarfile

                with tarfile.open(download_path, "r:gz") as tar:
                    tar.extract("cloudflared", tmpdir_path, filter="data")
                binary_path = tmpdir_path / "cloudflared"
            else:
                # Linux and Windows releases are the bare binary.
                binary_path = download_path

            # Install to PATH
            if system == "windows":
                # Windows: install to ~/scoop/shims or similar
                install_dir = Path.home() / "scoop" / "shims"
                install_dir.mkdir(parents=True, exist_ok=True)
                dest = install_dir / "cloudflared.exe"
            else:
                # Linux/macOS: install to /usr/local/bin (needs sudo) or ~/.local/bin
                install_dir = Path("/usr/local/bin")
                if not os.access(install_dir, os.W_OK):
                    install_dir = Path.home() / ".local" / "bin"
                    install_dir.mkdir(parents=True, exist_ok=True)
                dest = install_dir / "cloudflared"

            shutil.copy2(binary_path, dest)
            if system != "windows":
                dest.chmod(0o755)

            await job.log(f"Installed cloudflared to {dest}")

    def service_installed(self) -> bool:
        if sys.platform == "win32":
            query = ["schtasks", "/Query", "/TN", _WINDOWS_TASK]
            return subprocess.run(query, capture_output=True).returncode == 0
        if sys.platform == "darwin":
            return _plist_path().exists()
        return _SYSTEMD_UNIT.exists() and not _foreign_unit()

    async def configure_service(
        self,
        job: Any,
        enabled: bool,
        ports: dict[str, int] | None = None,
        provider_config: dict | None = None,
    ) -> None:
        """Configure systemd/launchd/Task Scheduler for auto-start.

        Only a named tunnel can run as a service (a quick tunnel's URL changes on each
        start). The service runs `cloudflared tunnel run --token-file <file>`; the file
        holds the tunnel token and is readable by its owner only. The tunnel's routes
        (hostname -> local port) come from Cloudflare, so `ports` is accepted for
        signature compatibility but not used in the service command. Turning it off
        when Athena has no service here does nothing."""
        import platform

        system = platform.system().lower()
        if system == "linux" and _foreign_unit():
            if not enabled:
                await job.log(f"{_SYSTEMD_UNIT} isn't Athena's; left as it is")
                return
            raise RuntimeError(
                f"{_SYSTEMD_UNIT} already exists and Athena didn't make it. Remove it "
                "(`cloudflared service uninstall`) or keep using it instead"
            )
        if enabled:
            config = provider_config or {}
            token = config.get("api_token")
            if config.get("quick_tunnel", True) or not token:
                raise ValueError(
                    "Auto-start needs a named tunnel: turn off quick tunnel and save its token"
                )
            binary = find_binary("cloudflared")
            if binary is None:
                raise RuntimeError("cloudflared isn't installed")
            token_path = servicefiles.private_dir() / _TOKEN_FILE
            servicefiles.write_private(token_path, token)
            argv = [binary, "tunnel", "--no-autoupdate", "run", "--token-file", str(token_path)]
        elif not await asyncio.to_thread(self.service_installed):
            await job.log("There's no auto-start service to remove")
            return
        else:
            argv = []

        if system == "linux":
            await self._configure_systemd(job, enabled, argv)
        elif system == "darwin":
            await self._configure_launchd(job, enabled, argv)
        elif system == "windows":
            await self._configure_windows_task(job, enabled, argv)
        if not enabled:
            servicefiles.remove_private(servicefiles.private_dir() / _TOKEN_FILE)

    async def _configure_systemd(self, job: Any, enabled: bool, argv: list[str]) -> None:
        """Configure systemd service."""
        service_content = f"""[Unit]
Description=Cloudflare Tunnel
After=network.target

[Service]
Type=simple
{servicefiles.unit_user_line()}ExecStart={shlex.join(argv)}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
"""
        if enabled:
            netshare.write_atomic(_SYSTEMD_UNIT, service_content)
            netshare.systemctl("daemon-reload")
            netshare.systemctl("enable", "cloudflared")
            netshare.systemctl("restart", "cloudflared")  # it may hold an old token
            await job.log("Enabled cloudflared systemd service")
        else:
            netshare.systemctl("stop", "cloudflared")
            netshare.systemctl("disable", "cloudflared")
            netshare.remove_file(_SYSTEMD_UNIT)
            netshare.systemctl("daemon-reload")
            await job.log("Disabled cloudflared systemd service")

    async def _configure_launchd(self, job: Any, enabled: bool, argv: list[str]) -> None:
        """Configure launchd agent."""
        args = "\n".join(f"        <string>{escape(a)}</string>" for a in argv)
        plist_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.athena.tunnel.cloudflare</string>
    <key>ProgramArguments</key>
    <array>
{args}
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
</dict>
</plist>
"""
        plist_path = _plist_path()
        if enabled:
            plist_path.parent.mkdir(parents=True, exist_ok=True)
            if plist_path.exists():  # loading again wouldn't pick up a new token
                subprocess.run(["launchctl", "unload", str(plist_path)], check=False)
            plist_path.write_text(plist_content)
            _run(["launchctl", "load", str(plist_path)])
            await job.log("Enabled cloudflared launchd agent")
        else:
            subprocess.run(["launchctl", "unload", str(plist_path)], check=False)
            if plist_path.exists():
                plist_path.unlink()
            await job.log("Disabled cloudflared launchd agent")

    async def _configure_windows_task(self, job: Any, enabled: bool, argv: list[str]) -> None:
        """Configure Windows Task Scheduler."""
        if enabled:
            cmd = [
                "schtasks",
                "/Create",
                "/TN",
                _WINDOWS_TASK,
                "/TR",
                servicefiles.windows_command(argv),
                "/SC",
                "ONLOGON",
                "/RL",
                "HIGHEST",
                "/F",
            ]
            _run(cmd)
            await job.log("Enabled cloudflared Windows scheduled task")
        else:
            # Deleting a task leaves its running copy; /End fails when there's none.
            subprocess.run(["schtasks", "/End", "/TN", _WINDOWS_TASK], capture_output=True)
            _run(["schtasks", "/Delete", "/TN", _WINDOWS_TASK, "/F"])
            await job.log("Disabled cloudflared Windows scheduled task")
