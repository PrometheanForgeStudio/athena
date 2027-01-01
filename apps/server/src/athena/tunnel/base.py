"""Base classes and types for tunnel providers."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TunnelStatus:
    """Current tunnel status."""

    running: bool
    public_url: str | None = None
    """Primary public URL (the default/ephemeral address, or the first mapped one)."""
    public_urls: dict[str, str] = None  # type: ignore[assignment]
    """Public hostname -> public URL. The empty-string key is the default address."""
    provider: str | None = None
    detail: str | None = None
    config: dict | None = None
    proxy_url: str | None = None
    """Local URL the reverse proxy listens on (e.g. http://127.0.0.1:8421),
    so the UI can show the local address Athena is reachable at."""


@dataclass(frozen=True)
class TunnelConfig:
    """Configuration for a tunnel provider."""

    ports: dict[str, int] = None  # type: ignore[assignment]
    """Public hostname -> local port. The empty-string key is the default address
    (Athena's own port when the map is empty). The default port points at the
    reverse proxy (Caddy) when path routing is on, else Athena's own port."""
    provider_config: dict | None = None
    proxy_port: int | None = None
    """Local port the reverse proxy listens on; tunnel providers funnel this port
    so all path prefixes share one public address."""


class TunnelProvider(ABC):
    """Abstract base class for tunnel providers."""

    @property
    @abstractmethod
    def capability_id(self) -> str:
        """The capability ID this provider implements (e.g., 'tunnel.cloudflare')."""
        pass

    @property
    @abstractmethod
    def label(self) -> str:
        """Human-readable label for the provider."""
        pass

    @abstractmethod
    async def start(self, job: Any, config: TunnelConfig) -> str:
        """Start the tunnel. Returns the public URL."""
        pass

    @abstractmethod
    async def stop(self, job: Any) -> None:
        """Stop the tunnel."""
        pass

    def shutdown(self) -> None:  # noqa: B027 - optional hook, no-op by default
        """Stop a tunnel process Athena owns when the server exits."""

    @abstractmethod
    def status(self) -> TunnelStatus:
        """Get current tunnel status."""
        pass

    @abstractmethod
    def get_config_schema(self) -> dict:
        """Return JSON schema for the provider's configuration form."""
        pass

    @abstractmethod
    async def install(self, job: Any) -> None:
        """Download and install the tunnel binary."""
        pass

    def service_installed(self) -> bool:
        """Whether an auto-start service Athena can safely remove is there."""
        return False

    def disable_needs_root(self) -> bool:
        """Whether turning auto-start off changes a system service (on Linux)."""
        return self.service_installed()

    @abstractmethod
    async def configure_service(
        self,
        job: Any,
        enabled: bool,
        ports: dict[str, int] | None = None,
        provider_config: dict | None = None,
    ) -> None:
        """Enable/disable auto-start service (systemd/launchd/Task Scheduler).

        `ports` maps public hostname -> local port (the `tunnel_ports` setting;
        the empty-string key is the default port). `provider_config` has the
        decrypted settings (tokens) the service needs."""
        pass
