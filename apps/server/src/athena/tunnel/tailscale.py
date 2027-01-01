"""Tailscale Funnel provider implementation."""

import asyncio
import json
import logging
import os
import platform
import shutil
import subprocess
import urllib.request
from typing import Any

from athena.files import netshare
from athena.platform.detect import tailscale_paths
from athena.platform.probe import current_os
from athena.tunnel.base import TunnelConfig, TunnelProvider, TunnelStatus
from athena.tunnel.process import find_binary

log = logging.getLogger(__name__)


_TIMEOUT = 30
INSTALL_SCRIPT = "https://tailscale.com/install.sh"


def binary() -> str:
    """The tailscale CLI: on PATH, from Homebrew, or inside the app bundle or the MSI's
    folder. Plain "tailscale" when none is found, so the error names the tool."""
    extra = tailscale_paths(current_os(), os.environ.get("PROGRAMFILES"))
    return find_binary("tailscale", extra) or "tailscale"


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Run `tailscale <args>`."""
    return subprocess.run([binary(), *args], capture_output=True, text=True, timeout=timeout)


def install_command(system: str | None = None) -> list[str] | None:
    """The package-manager command that installs Tailscale here, or None.

    macOS: the Homebrew formula (open source, BSD-3-Clause, no password). The cask
    is a .pkg that needs sudo, which Athena can't answer as a service. Its daemon
    still needs root, so the job tells the admin how to start it. Windows: winget.
    Linux has no single package manager: `install()` runs Tailscale's install script.
    """
    system = (system or platform.system()).lower()
    if system == "darwin" and (brew := shutil.which("brew")):
        return [brew, "install", "tailscale"]
    if system == "windows" and (winget := shutil.which("winget")):
        return [
            winget,
            "install",
            "--id",
            "Tailscale.Tailscale",
            "--exact",
            "--silent",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ]
    return None


def _fetch_script() -> str:
    with urllib.request.urlopen(INSTALL_SCRIPT, timeout=_TIMEOUT) as response:
        return response.read().decode("utf-8")


def funnel_url_from(serve_config: dict) -> str | None:
    """Athena's public URL from `tailscale funnel status --json`, or None when it has none.
    Other funnelled ports are port mappings (`tailscale_ports.py`), not Athena.

    `AllowFunnel` maps `<node>.<tailnet>.ts.net:<port>` to true for each funnelled port.
    """
    for host_port, allowed in (serve_config.get("AllowFunnel") or {}).items():
        host, _, port = host_port.rpartition(":")
        if allowed and port == "443":
            return f"https://{host}"
    return None


def _funnel_url() -> str | None:
    result = _run(["funnel", "status", "--json"], _TIMEOUT)
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return funnel_url_from(json.loads(result.stdout))


def _net_service(verb: str, wanted: str) -> None:
    """`net start|stop Tailscale`, which also fails when the service is already there."""
    try:
        netshare.run_command(["net", verb, "Tailscale"], f"{verb} the Tailscale service")
    except netshare.ShareReloadFailed:
        query = subprocess.run(["sc", "query", "Tailscale"], capture_output=True, text=True)
        if wanted not in query.stdout:
            raise


class TailscaleTunnelProvider(TunnelProvider):
    """Tailscale Funnel provider."""

    @property
    def capability_id(self) -> str:
        return "tunnel.tailscale"

    @property
    def label(self) -> str:
        return "Tailscale Funnel"

    async def start(self, job: Any, config: TunnelConfig) -> str:
        """Turn on Tailscale Funnel for the port, in the background. Returns the URL.

        Without `--bg`, `tailscale funnel <port>` stays in the foreground until it's
        interrupted, and the job would never finish.
        """
        ports = dict(config.ports or {})
        _, port = next(iter(ports.items())) if ports else ("", 80)
        await job.log(f"Turning on Tailscale Funnel for http://localhost:{port}")
        result = await asyncio.to_thread(_run, ["funnel", "--bg", str(port)], _TIMEOUT)
        if result.returncode != 0:
            raise RuntimeError(
                f"Failed to start Tailscale Funnel: {result.stderr or result.stdout}"
            )
        url = await asyncio.to_thread(_funnel_url)
        if url is None:
            raise RuntimeError("Tailscale Funnel was turned on but reports no public URL")
        return url

    async def stop(self, job: Any) -> None:
        """Turn off Tailscale Funnel on HTTPS port 443 (where `funnel --bg` puts it)."""
        result = await asyncio.to_thread(_run, ["funnel", "--https=443", "off"], _TIMEOUT)
        if result.returncode != 0:
            raise RuntimeError(f"Failed to stop Tailscale Funnel: {result.stderr or result.stdout}")

    def status(self) -> TunnelStatus:
        """Check Tailscale Funnel status."""
        try:
            result = _run(["status", "--json"], _TIMEOUT)
            if result.returncode != 0:
                return TunnelStatus(
                    running=False,
                    provider="tailscale",
                    detail="Tailscale not running",
                )
            status = json.loads(result.stdout)
            backend_state = status.get("BackendState", "")
            if backend_state != "Running":
                return TunnelStatus(
                    running=False,
                    provider="tailscale",
                    detail=f"Tailscale not logged in (state: {backend_state})",
                )
            public_url = _funnel_url()
            running = public_url is not None
            tailnet_name = status.get("CurrentTailnet", {}).get("MagicDNSSuffix", "tailnet")
            return TunnelStatus(
                running=running,
                public_url=public_url,
                provider="tailscale",
                detail=(
                    f"Logged in to {tailnet_name}"
                    + (" - Funnel active" if running else " - Funnel inactive")
                ),
            )
        except Exception as e:
            return TunnelStatus(
                running=False,
                provider="tailscale",
                detail=f"Status check failed: {e}",
            )

    def get_config_schema(self) -> dict:
        """Return JSON schema for Tailscale Funnel configuration."""
        return {
            "type": "object",
            "properties": {
                "tailnet_name": {
                    "type": "string",
                    "title": "Tailnet",
                    "description": "Your Tailscale tailnet (detected automatically)",
                    "readOnly": True,
                },
            },
            "required": [],
        }

    async def install(self, job: Any) -> None:
        """Install Tailscale: Homebrew on macOS, winget on Windows, the official script
        on Linux (as root: the script would ask for a sudo password otherwise)."""
        from athena.jobs import run_or_fail

        system = platform.system().lower()
        if system == "linux":
            if not (hasattr(os, "geteuid") and os.geteuid() == 0):
                raise RuntimeError(
                    "Installing Tailscale needs root, and Athena isn't running as root. "
                    "Install it from https://tailscale.com/download/linux, then try again."
                )
            await job.log(f"Downloading {INSTALL_SCRIPT}")
            script = await asyncio.to_thread(_fetch_script)
            await run_or_fail(job, ["sh", "-s"], "Tailscale install script", stdin=script)
        else:
            argv = install_command(system)
            if argv is None:
                manager = "Homebrew" if system == "darwin" else "winget"
                raise RuntimeError(
                    f"Athena installs Tailscale with {manager}, which isn't installed here. "
                    "Install Tailscale from https://tailscale.com/download, then try again."
                )
            await job.log(f"Installing Tailscale with {os.path.basename(argv[0])}")
            await run_or_fail(job, argv, "Installing Tailscale")

        if system == "darwin":
            await job.log(
                "Tailscale installed. Its daemon needs root: run "
                "`sudo brew services start tailscale`, then `tailscale up` to sign in."
            )
        else:
            await job.log("Tailscale installed. Run `tailscale up` to sign in.")

    def disable_needs_root(self) -> bool:
        """`tailscaled` is a system daemon. It isn't Athena's to remove (`service_installed`
        stays False, so switching provider leaves it running)."""
        return True

    async def configure_service(
        self,
        job: Any,
        enabled: bool,
        ports: dict[str, int] | None = None,
        provider_config: dict | None = None,
    ) -> None:
        """Configure auto-start. Tailscale runs as a system daemon (tailscaled). Raises when
        the service manager refuses."""
        import platform

        system = platform.system().lower()
        state = "Enabled" if enabled else "Disabled"

        if system == "linux":
            args = ["enable", "--now"] if enabled else ["disable"]
            netshare.systemctl(*args, "tailscaled")
            await job.log(f"{state} tailscaled systemd service")
        elif system == "darwin":
            # macOS: tailscale runs as a launch daemon installed by the pkg
            plist = "/Library/LaunchDaemons/com.tailscale.tailscaled.plist"
            netshare.run_command(
                ["launchctl", "load" if enabled else "unload", plist], "change tailscaled"
            )
            await job.log(f"{state} tailscaled launchd daemon")
        elif system == "windows":
            # Windows: Tailscale runs as a service
            start = "auto" if enabled else "demand"
            netshare.run_command(
                ["sc", "config", "Tailscale", "start=", start], "configure the Tailscale service"
            )
            _net_service("start" if enabled else "stop", "RUNNING" if enabled else "STOPPED")
            await job.log(f"{state} Tailscale Windows service")
