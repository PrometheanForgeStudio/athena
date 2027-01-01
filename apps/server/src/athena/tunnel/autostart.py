"""Starting the configured tunnel: from the API and, when enabled, when the server boots.

The tunnel exposes one local port on a public address. Caddy (path-based routing) has
its own settings and lifecycle (`athena.caddy`); the tunnel only points at it.
"""

import asyncio
import logging
from urllib.parse import urlsplit

from fastapi import FastAPI

from athena import system_settings
from athena.jobs import Job
from athena.system_settings import SystemSettings
from athena.tunnel import get_provider
from athena.tunnel.base import TunnelConfig, TunnelProvider

log = logging.getLogger(__name__)


def local_ports(app: FastAPI, settings: SystemSettings) -> dict[str, int]:
    """What the tunnel exposes: the configured ports, else Caddy when the admin chose to
    publish the apps too (`caddy.tunnel`), else Athena itself.

    Athena's port may be Caddy's, which serves the apps, so Athena alone is its loopback
    listener: also for a configured port that names Athena's."""
    caddy = app.state.caddy
    settings_now = caddy.settings
    publish = settings_now.enabled and settings_now.tunnel and caddy.process.installed
    http_port = app.state.settings.port
    athena = http_port if publish else caddy.front.inside_port or http_port
    if settings.tunnel_ports:
        return {
            name: athena if port == http_port else port
            for name, port in settings.tunnel_ports.items()
        }
    return {"": caddy.port if publish else athena}


def start_job(app: FastAPI, provider: TunnelProvider, settings: SystemSettings) -> Job:
    """Start `provider` as a job. Raises `athena.crypto.SecretError` if a secret won't
    decrypt."""
    provider_config = system_settings.provider_config(settings, app.state.secret_box)
    config = TunnelConfig(ports=local_ports(app, settings), provider_config=provider_config)

    async def body(job: Job) -> None:
        url = await provider.start(job, config)
        # Coming up takes a while: remote access may have been turned off meanwhile.
        if replaced(settings, system_settings.load(app.state.settings_file)) is provider:
            await provider.stop(job)
            await job.log("Remote access was changed while the tunnel started; stopped it")
            return
        await job.log(f"Tunnel started: {url}")
        await job.log(f"RESULT: {url}")

    return app.state.jobs.start(f"Start {provider.label} tunnel", body)


def carries(provider: TunnelProvider, hostname: str | None) -> bool:
    """Whether `hostname` is one the running tunnel serves: the caller came through it."""
    status = provider.status()
    urls = [status.public_url, *(status.public_urls or {}).values()]
    return any(url and urlsplit(url).hostname == hostname for url in urls)


def replaced(before: SystemSettings, after: SystemSettings) -> TunnelProvider | None:
    """The provider that must stop: remote access went off, or another one took over."""
    if not before.tunnel_enabled or not before.tunnel_provider:
        return None
    if after.tunnel_enabled and after.tunnel_provider == before.tunnel_provider:
        return None
    return get_provider(f"tunnel.{before.tunnel_provider}")


def stop_replaced(app: FastAPI, provider: TunnelProvider) -> None:
    """Stop `provider`'s tunnel and its auto-start service, as a job: once its settings
    are gone from the page, nothing else would."""

    async def body(job: Job) -> None:
        # Athena's own process first: removing a service can fail (no root, say).
        if (await asyncio.to_thread(provider.status)).running:
            await provider.stop(job)
            await job.log("Tunnel stopped")
        if await asyncio.to_thread(provider.service_installed):
            try:
                await provider.configure_service(job, False)
            except Exception as exc:
                raise RuntimeError(
                    f"Couldn't remove the {provider.label} auto-start service: {exc}. Without "
                    "the computer's password, remove it in a terminal with systemctl."
                ) from exc

    app.state.jobs.start(f"Stop {provider.label} tunnel", body)


def auto_start(app: FastAPI) -> Job | None:
    """Start the tunnel at boot when it's enabled, has a provider and `tunnel_auto_start`
    is on. Never raises: a broken tunnel must not stop the server. Returns the job, if any."""
    try:
        settings = system_settings.load(app.state.settings_file)
        if not (settings.tunnel_enabled and settings.tunnel_auto_start):
            return None
        provider = get_provider(f"tunnel.{settings.tunnel_provider}")
        if provider is None:
            return None
        if provider.status().running:
            return None
        log.info("Starting the %s tunnel (auto-start is on)", provider.label)
        return start_job(app, provider, settings)
    except Exception:
        log.exception("Tunnel auto-start failed")
        return None
