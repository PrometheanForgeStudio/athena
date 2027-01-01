"""Tunnel API endpoints: expose one local port on a public address via a provider."""

import asyncio
import logging

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from athena import audit, system_settings
from athena.api.elevation import host_password
from athena.api.netshares import HostPassword
from athena.auth.deps import Authed, DbSession, SettingsStore, require_admin, require_user
from athena.crypto import SecretBox, SecretError
from athena.files import netshare
from athena.jobs import Job, JobManager
from athena.platform.store import CapabilityStore
from athena.system_settings import SystemSettings, load, save
from athena.tunnel import autostart as tunnel_autostart
from athena.tunnel import get_provider, publish, servicefiles, tailscale_ports
from athena.tunnel.autostart import start_job
from athena.tunnel.base import TunnelProvider

log = logging.getLogger(__name__)

router = APIRouter(prefix="/tunnel", tags=["tunnel"], dependencies=[require_user])


def _jobs(request: Request) -> JobManager:
    return request.app.state.jobs


def _box(request: Request) -> SecretBox:
    return request.app.state.secret_box


def _known_hosts(request: Request, settings: SystemSettings) -> set[str]:
    """Athena's addresses on the configured tunnel. They work with no process of
    Athena's own (a service runs it), so its status doesn't name them."""
    hosts = {str(settings.tunnel_config.get("domain") or "").lower()}
    if settings.tunnel_provider == "cloudflare":  # earlier addresses work too
        rows = request.app.state.publisher.rows()
        hosts |= {r.hostname for r in rows if r.app_name == publish.ATHENA}
    return hosts - {""}


def check_replaced(
    request: Request, before: SystemSettings, after: SystemSettings
) -> TunnelProvider | None:
    """The provider to stop once `after` is saved. Refuses to swap the tunnel the admin
    is connected through; turning remote access off is their call. Blocking."""
    provider = tunnel_autostart.replaced(before, after)
    switching = provider is not None and after.tunnel_enabled
    if switching and (
        tunnel_autostart.carries(provider, request.url.hostname)
        or request.url.hostname in _known_hosts(request, before)
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "You're connected through this tunnel. Open Athena on your network to change it",
        )
    # Removing its service takes the password, which this change doesn't carry: without
    # this the tunnel would stay public while the page says it's off.
    if provider is not None and servicefiles.needs_sudo() and provider.service_installed():
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Turn off starting {provider.label} on boot first: it needs your password",
        )
    return provider


class TunnelStatusResponse(BaseModel):
    running: bool
    public_url: str | None = None
    public_urls: dict[str, str] | None = None
    """Public hostname -> public URL. The empty-string key is the default address."""
    provider: str | None = None
    detail: str | None = None
    config: dict | None = None
    capability_status: str | None = None  # ready/stopped/missing
    service_needs_password: bool = False
    """Turning auto-start on or off asks for the computer's password (sudo)."""


class TunnelConfigRequest(BaseModel):
    provider: str | None = None
    config: dict = {}
    auto_start: bool | None = None
    ports: dict[str, int] | None = None
    """Public hostname -> local port. The empty-string key is the default port."""


class TunnelStartResponse(BaseModel):
    job_id: str


class TunnelInstallRequest(BaseModel):
    provider: str


class TunnelConfigResponse(BaseModel):
    ok: bool
    settings: SystemSettings
    """Secrets are never returned; `settings.tunnel_secrets_set` lists the stored ones."""


@router.get("/status", response_model=TunnelStatusResponse)
async def get_tunnel_status(request: Request, settings_file: SettingsStore) -> TunnelStatusResponse:
    """Get current tunnel status."""
    settings = load(settings_file)
    # The auto-start switch shows whether or not the tunnel is on.
    needs_password = servicefiles.needs_sudo()

    if not settings.tunnel_enabled or not settings.tunnel_provider:
        return TunnelStatusResponse(
            service_needs_password=needs_password,
            running=False,
            provider=None,
            detail="Tunnel disabled",
            capability_status="missing",
        )

    provider = get_provider(f"tunnel.{settings.tunnel_provider}")
    if not provider:
        return TunnelStatusResponse(
            service_needs_password=needs_password,
            running=False,
            provider=settings.tunnel_provider,
            detail="Unknown provider",
            capability_status="missing",
        )

    # Check capability manifest for binary installation status
    store: CapabilityStore = request.app.state.capabilities
    caps = {c.id: c for c in (await store.get()).capabilities}
    capability_id = f"tunnel.{settings.tunnel_provider}"
    cap = caps.get(capability_id)

    tunnel_status = await asyncio.to_thread(provider.status)  # runs a program

    # Determine capability_status based on binary availability and tunnel running state
    if cap and cap.status == "missing":
        capability_status = "not_installed"
    elif tunnel_status.running:
        capability_status = "ready"
    else:
        capability_status = "stopped"

    return TunnelStatusResponse(
        service_needs_password=needs_password,
        running=tunnel_status.running,
        public_url=tunnel_status.public_url,
        public_urls=tunnel_status.public_urls,
        provider=tunnel_status.provider,
        detail=tunnel_status.detail,
        config=tunnel_status.config,
        capability_status=capability_status,
    )


@router.post("/start", response_model=TunnelStartResponse, dependencies=[require_admin])
async def start_tunnel(
    request: Request,
    settings_file: SettingsStore,
    current_user: Authed,
) -> TunnelStartResponse:
    """Start the tunnel (admin only)."""
    settings = load(settings_file)

    if not settings.tunnel_enabled:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tunnel not enabled")

    if not settings.tunnel_provider:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="No tunnel provider configured"
        )

    provider = get_provider(f"tunnel.{settings.tunnel_provider}")
    if not provider:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown provider")

    try:
        job = start_job(request.app, provider, settings)
    except SecretError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    return TunnelStartResponse(job_id=job.id)


@router.post("/stop", response_model=TunnelStartResponse, dependencies=[require_admin])
async def stop_tunnel(
    request: Request,
    settings_file: SettingsStore,
    current_user: Authed,
) -> TunnelStartResponse:
    """Stop the tunnel (admin only)."""
    settings = load(settings_file)

    if not settings.tunnel_provider:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="No tunnel provider configured"
        )

    provider = get_provider(f"tunnel.{settings.tunnel_provider}")
    if not provider:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown provider")

    jobs = _jobs(request)

    async def stop_job(job: Job) -> None:
        try:
            await provider.stop(job)
            await job.log("Tunnel stopped")
        except Exception as e:
            await job.log(f"Tunnel stop failed: {e}")
            raise

    job = jobs.start(
        f"Stop {provider.label} tunnel",
        stop_job,
    )

    return TunnelStartResponse(job_id=job.id)


@router.put("/config", response_model=TunnelConfigResponse, dependencies=[require_admin])
async def update_tunnel_config(
    request: Request,
    body: TunnelConfigRequest,
    settings_file: SettingsStore,
    current_user: Authed,
) -> TunnelConfigResponse:
    """Update tunnel configuration (admin only).

    Secrets left empty or out of `config` keep their stored value; `null` clears one."""
    settings = load(settings_file)
    before = settings.model_copy()

    if body.provider is not None:
        settings.tunnel_provider = body.provider
    if body.config:
        settings.tunnel_config = system_settings.merge_tunnel_config(
            settings.tunnel_config, body.config, _box(request)
        )
    if body.auto_start is not None:
        settings.tunnel_auto_start = body.auto_start
    if body.ports is not None:
        settings.tunnel_ports = body.ports

    old_tunnel = await asyncio.to_thread(check_replaced, request, before, settings)
    await asyncio.to_thread(save, settings_file, settings)
    if old_tunnel:
        tunnel_autostart.stop_replaced(request.app, old_tunnel)

    return TunnelConfigResponse(ok=True, settings=system_settings.public(settings))


@router.post("/install", dependencies=[require_admin])
async def install_tunnel_binary(
    request: Request,
    body: TunnelInstallRequest,
    settings_file: SettingsStore,
    db: DbSession,
    current_user: Authed,
) -> TunnelStartResponse:
    """Download and install tunnel binary (admin only)."""
    provider = get_provider(f"tunnel.{body.provider}")
    if not provider:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown provider")

    jobs = _jobs(request)
    store: CapabilityStore = request.app.state.capabilities

    async def install_job(job: Job) -> None:
        try:
            await provider.install(job)
            await job.log(f"{provider.label} installed successfully")
        except Exception as e:
            await job.log(f"Install failed: {e}")
            raise
        finally:
            # The status route reads the cached manifest, which still says "missing"
            # until detection runs again. Re-run it even after a failure: the tool may
            # be there anyway (a step after the install failed). A detection error
            # must not replace the install's own outcome.
            try:
                await store.refresh()
            except Exception:
                log.exception("capability detection after the tunnel install failed")

    job = jobs.start(
        f"Install {provider.label}",
        install_job,
    )

    return TunnelStartResponse(job_id=job.id)


@router.put("/service", dependencies=[require_admin])
async def configure_tunnel_service(
    request: Request,
    enabled: bool,
    settings_file: SettingsStore,
    current_user: Authed,
    db: DbSession,
    password: HostPassword = None,
) -> TunnelStartResponse:
    """Enable/disable auto-start service (admin only)."""
    settings = load(settings_file)

    if not settings.tunnel_provider:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="No tunnel provider configured"
        )

    provider = get_provider(f"tunnel.{settings.tunnel_provider}")
    if not provider:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown provider")

    jobs = _jobs(request)
    try:
        provider_config = system_settings.provider_config(settings, _box(request))
    except SecretError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e

    elevation = None
    if servicefiles.needs_sudo() and (
        enabled or await asyncio.to_thread(provider.disable_needs_root)
    ):
        elevation = await host_password(request, db, current_user.user.username, password)

    # Persist the auto-start flag synchronously so the PUT response reflects it
    # (the provider's configure_service runs in a background job).
    settings.tunnel_auto_start = enabled
    await asyncio.to_thread(save, settings_file, settings)

    ports = tunnel_autostart.local_ports(request.app, settings)

    async def service_job(job: Job) -> None:
        try:
            with netshare.elevated(elevation):
                await provider.configure_service(
                    job, enabled, ports=ports, provider_config=provider_config
                )
            await job.log(f"Auto-start service {'enabled' if enabled else 'disabled'}")
        except Exception as e:
            await job.log(f"Service config failed: {e}")
            raise

    job = jobs.start(
        f"{'Enable' if enabled else 'Disable'} auto-start for {provider.label}",
        service_job,
    )

    return TunnelStartResponse(job_id=job.id)


class PortMappingOut(BaseModel):
    port: int
    public: bool
    """On the internet (Funnel). False: the tailnet only."""
    target: str
    url: str | None


class PortMappingIn(BaseModel):
    port: int = Field(ge=1, le=65535)
    """On the Tailscale address."""
    local_port: int = Field(ge=1, le=65535)
    public: bool = False


async def _mappings() -> list[tailscale_ports.Mapping]:
    try:
        return await asyncio.to_thread(tailscale_ports.list_mappings)
    except tailscale_ports.PortMappingError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc


async def _mappings_out() -> list[PortMappingOut]:
    return [
        PortMappingOut(port=m.port, public=m.public, target=m.target, url=m.url)
        for m in await _mappings()
    ]


@router.get("/ports", operation_id="listTunnelPorts", dependencies=[require_admin])
async def list_tunnel_ports() -> list[PortMappingOut]:
    """Port mappings on the Tailscale address, without Athena's own (443)."""
    return await _mappings_out()


@router.post("/ports", operation_id="addTunnelPort", dependencies=[require_admin])
async def add_tunnel_port(
    body: PortMappingIn,
    request: Request,
    settings_file: SettingsStore,
    user: Authed,
    db: DbSession,
) -> list[PortMappingOut]:
    """Forward a port of the Tailscale address to a port of this computer."""
    if body.public and body.port not in tailscale_ports.FUNNEL_PORTS:
        allowed = " or ".join(map(str, tailscale_ports.FUNNEL_PORTS))
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"A public port has to be {allowed}"
        )
    https = settings_file.section("https")
    reserved = {tailscale_ports.ATHENA_PORT, request.app.state.settings.port}
    if https.mode != "off":
        reserved.add(https.port)
    if body.port in reserved:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Athena uses port {body.port}")
    if any(m.port == body.port for m in await _mappings()):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Port {body.port} is already mapped")
    try:
        await asyncio.to_thread(tailscale_ports.add, body.port, body.local_port, public=body.public)
    except tailscale_ports.PortMappingError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    reach = "public" if body.public else "tailnet"
    audit.record(
        db, user.user.username, "tunnel.port.add", str(body.port), f"{body.local_port}, {reach}"
    )
    return await _mappings_out()


@router.delete("/ports/{port}", operation_id="removeTunnelPort", dependencies=[require_admin])
async def remove_tunnel_port(port: int, user: Authed, db: DbSession) -> list[PortMappingOut]:
    mapping = next((m for m in await _mappings() if m.port == port), None)
    if mapping is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Port {port} isn't mapped")
    try:
        await asyncio.to_thread(tailscale_ports.remove, mapping)
    except tailscale_ports.PortMappingError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    audit.record(db, user.user.username, "tunnel.port.remove", str(port))
    return await _mappings_out()
