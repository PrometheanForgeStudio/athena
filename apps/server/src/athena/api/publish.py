"""Settings for public addresses, and publishing one app. Admins only (see main.py)."""

import asyncio
import re

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from athena import audit, system_settings
from athena.api.apps import AppName
from athena.auth.deps import Authed, DbSession, SettingsStore
from athena.caddy.routes import check_target
from athena.crypto import SecretError
from athena.db.models import App
from athena.jobs import Job, JobOut
from athena.tunnel import get_provider, publish
from athena.tunnel.autostart import local_ports
from athena.tunnel.base import TunnelConfig
from athena.tunnel.cloudflare_api import CloudflareError
from athena.tunnel.process import find_binary

router = APIRouter(prefix="/publish", tags=["publish"])

_EMAIL = r"^[^@\s,]+@[^@\s,]+\.[^@\s,]+$"


class PublishedOut(BaseModel):
    app: str
    hostname: str
    url: str
    protected: bool
    target: str | None = None
    """Set for a mapping the admin made (`app` is then empty)."""


class AddressCheckOut(BaseModel):
    hostname: str
    dns: bool
    """Its DNS record exists and leads to the tunnel."""
    route: bool
    """The tunnel routes it."""


class PublishingOut(BaseModel):
    missing: list[str]
    """What's still needed before an app can be published: "tunnel", "domain", "token"."""
    domain: str
    base: str
    athena_host: str
    """The address stored for Athena, "" for none. It may not exist in Cloudflare yet."""
    athena_protected: bool
    athena_url: str | None
    """Athena's own public address, when Athena made it."""
    old_athena_urls: list[str]
    """Earlier addresses of Athena's, which work until the admin removes them."""
    tunnel_name: str
    emails: list[str]
    publish_all: bool
    protect_all: bool
    excluded: list[str]
    """Apps `publish_all` leaves alone."""
    app_names: list[str]
    token_set: bool
    error: str | None
    """Why the last background update of the addresses failed."""
    apps: list[PublishedOut]


class PublishingIn(BaseModel):
    """Fields left out keep their value."""

    domain: str | None = Field(default=None, max_length=253)
    base: str | None = Field(default=None, max_length=63)
    emails: list[str] | None = Field(default=None, max_length=50)
    api_token: str | None = Field(default=None, max_length=512)
    publish_all: bool | None = None
    """Give every app with a web page an address."""
    protect_all: bool | None = None
    """Those addresses ask for an allowed email (Cloudflare Access)."""
    excluded: list[str] | None = Field(default=None, max_length=500)


class TunnelSetupIn(BaseModel):
    name: str = Field(min_length=1, max_length=63, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]*$")

    existing: bool = False
    """Use a tunnel already in the account. Its other routes are kept."""


class PublishIn(BaseModel):
    subdomain: str = Field(min_length=1, max_length=63)
    protect: bool = True
    """Ask for an allowed email first (Cloudflare Access)."""


class AthenaIn(BaseModel):
    subdomain: str = Field(min_length=1, max_length=63)
    protect: bool = False
    """Ask for an allowed email before Athena's own sign-in."""


class AddressIn(BaseModel):
    subdomain: str = Field(min_length=1, max_length=63)
    protect: bool
    target: str | None = Field(default=None, max_length=300)
    """A mapping's local address. Left out, it keeps its value."""


class MappingIn(BaseModel):
    subdomain: str = Field(min_length=1, max_length=63)
    target: str = Field(min_length=1, max_length=300)
    """A local address, such as `http://localhost:9119`."""
    protect: bool = True


def _publisher(request: Request) -> publish.Publisher:
    return request.app.state.publisher


def _out(request: Request) -> PublishingOut:
    try:
        settings = publish.settings_of(request.app)
    except SecretError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    rows = _publisher(request).rows()
    athena = [r for r in rows if r.app_name == publish.ATHENA]
    mine = [r.hostname for r in athena]
    return PublishingOut(
        missing=settings.missing,
        domain=settings.domain,
        base=settings.base,
        athena_host=settings.athena_host,
        athena_protected=any(r.protected for r in athena if r.hostname == settings.athena_host),
        athena_url=f"https://{settings.athena_host}" if settings.athena_host in mine else None,
        old_athena_urls=[f"https://{h}" for h in mine if h != settings.athena_host],
        tunnel_name=settings.tunnel_name,
        emails=settings.emails,
        publish_all=settings.publish_all,
        protect_all=settings.protect_all,
        excluded=sorted(settings.excluded),
        app_names=_publisher(request).app_names(),
        token_set=bool(settings.token),
        error=_publisher(request).error,
        apps=[
            PublishedOut(
                app="" if r.app_name == publish.MAPPING else r.app_name,
                target=r.target,
                hostname=r.hostname,
                url=f"https://{r.hostname}",
                protected=r.protected,
            )
            for r in rows
            if r.app_name != publish.ATHENA
        ],
    )


def _failed(exc: Exception) -> HTTPException:
    code = (
        status.HTTP_502_BAD_GATEWAY
        if isinstance(exc, CloudflareError)
        else status.HTTP_409_CONFLICT
    )
    return HTTPException(code, str(exc))


@router.get("", operation_id="getPublishing")
async def get_publishing(request: Request) -> PublishingOut:
    return _out(request)


@router.put("", operation_id="setPublishing")
async def set_publishing(
    body: PublishingIn, request: Request, store: SettingsStore, user: Authed, db: DbSession
) -> PublishingOut:
    settings = system_settings.load(store)
    plain = {k: v for k, v in settings.tunnel_config.items() if not system_settings.is_secret(k)}
    rows = _publisher(request).rows()
    published = any(r.app_name != publish.ATHENA for r in rows)
    before = [plain.get(k) or "" for k in ("publish_domain", "publish_base")]
    if body.domain is not None:
        domain = body.domain.strip().lower().strip(".")
        if domain and not publish.DOMAIN.fullmatch(domain):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "Enter a domain such as example.com"
            )
        plain["publish_domain"] = domain
    if body.base is not None:
        base = body.base.strip().lower()
        if base and not publish.LABEL.fullmatch(base):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "The base domain is one name: letters, digits and dashes",
            )
        plain["publish_base"] = base
    after = [plain.get(k) or "" for k in ("publish_domain", "publish_base")]
    if published and before != after:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Remove the public addresses before changing the domain"
        )
    if body.emails is not None:
        emails = [e.strip().lower() for e in body.emails if e.strip()]
        if any(not re.match(_EMAIL, e) for e in emails):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Enter valid emails")
        protected = any(r.protected and r.app_name != publish.ATHENA for r in rows)
        if not emails and protected:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Protected addresses need an allowed email. Remove them first",
            )
        if protected and ",".join(emails) != (plain.get("access_emails") or ""):
            plain[publish.EMAILS_PENDING] = True  # saved with them, so no restart loses it
        plain["access_emails"] = ",".join(emails)
    if body.api_token:
        plain[publish.TOKEN_KEY] = body.api_token.strip()
    before_all = publish.settings_of(request.app)
    if body.excluded is not None:
        plain["publish_excluded"] = ",".join(sorted(set(body.excluded)))
    if body.publish_all is not None:
        plain["publish_all"] = body.publish_all
    if body.protect_all is not None:
        plain["publish_all_open"] = not body.protect_all
    emails_after = plain.get("access_emails")
    if plain.get("publish_all") and not plain.get("publish_all_open") and not emails_after:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Add the emails that may sign in, or turn protection off"
        )
    merged = system_settings.merge_tunnel_config(
        settings.tunnel_config, plain, request.app.state.secret_box
    )
    owned = {k: plain[k] for k in system_settings.PUBLISH_KEYS if k in plain}
    settings.tunnel_config = {**merged, **owned}
    system_settings.save(store, settings)
    audit.record(db, user.user.username, "publish.settings", "cloudflare")
    after_all = publish.settings_of(request.app)
    if before_all.publish_all != after_all.publish_all:
        state = "on" if after_all.publish_all else "off"
        audit.record(db, user.user.username, "publish.all", state)
    # First what to take down or publish, so an email update that fails can't stop it.
    if (body.publish_all, body.protect_all, body.excluded) != (None, None, None):
        await _publisher(request).sync()
    if body.emails is not None and after_all.emails != before_all.emails:
        try:
            await _publisher(request).set_emails()
        except (CloudflareError, publish.PublishError) as exc:
            raise _failed(exc) from exc
    return _out(request)


@router.post("/sync", operation_id="syncPublishing")
async def sync_publishing(request: Request) -> PublishingOut:
    """Try again what failed: bring Cloudflare in line with the apps and settings."""
    await _publisher(request).retry()
    return _out(request)


@router.get("/check", operation_id="checkPublicAddresses")
async def check_addresses(request: Request) -> list[AddressCheckOut]:
    """Ask Cloudflare whether each address is really there."""
    try:
        found = await _publisher(request).check()
    except (CloudflareError, publish.PublishError, SecretError) as exc:
        raise _failed(exc) from exc
    return [AddressCheckOut(hostname=h, dns=dns, route=route) for h, dns, route in found]


@router.get("/zones", operation_id="listPublishingZones")
async def list_zones(request: Request) -> list[str]:
    """The domains the saved API token can see."""
    try:
        token = publish.settings_of(request.app).token
        if not token:
            raise publish.PublishError("Save the Cloudflare API token first")
        found = await asyncio.to_thread(publish.zones, token)
    except (CloudflareError, publish.PublishError, SecretError) as exc:
        raise _failed(exc) from exc
    return sorted(z["name"] for z in found)


@router.get("/tunnels", operation_id="listCloudflareTunnels")
async def list_tunnels(request: Request) -> list[str]:
    """The tunnels in the account of the chosen domain."""
    try:
        settings = publish.settings_of(request.app)
        if not settings.token or not settings.domain:
            raise publish.PublishError("Save the API token and choose a domain first")
        return await asyncio.to_thread(publish.tunnels, settings)
    except (CloudflareError, publish.PublishError, SecretError) as exc:
        raise _failed(exc) from exc


@router.post("/tunnel", operation_id="setUpTunnel", status_code=status.HTTP_202_ACCEPTED)
async def set_up_tunnel(
    body: TunnelSetupIn, request: Request, user: Authed, db: DbSession
) -> JobOut:
    """Create the Cloudflare tunnel, give Athena its address and start it, as a job."""
    provider = get_provider("tunnel.cloudflare")
    assert provider is not None
    if find_binary("cloudflared") is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Install cloudflared first")
    app = request.app
    by = user.user.username  # the request's database session is gone when the job runs

    async def run(job: Job) -> None:
        url = await _publisher(request).setup_tunnel(body.name, job.log, existing=body.existing)
        await _publisher(request).sync()  # "publish every app" has a tunnel now
        with Session(app.state.db.engine) as session:
            audit.record(session, by, "publish.add", "athena", url)
        if provider.status().running:
            try:
                await provider.stop(job)
            except RuntimeError as exc:  # an auto-start service holds the old token
                await job.log(f"{exc}. Turn auto-start off and on so it uses this tunnel")
        settings = system_settings.load(app.state.settings_file)
        config = TunnelConfig(
            ports=local_ports(app, settings),
            provider_config=system_settings.provider_config(settings, app.state.secret_box),
        )
        await provider.start(job, config)
        await job.log(f"RESULT: {url}")

    audit.record(db, by, "publish.tunnel", body.name)
    return app.state.jobs.start("Set up Cloudflare tunnel", run).out()


@router.put("/athena", operation_id="publishAthena")
async def publish_athena(
    body: AthenaIn, request: Request, user: Authed, db: DbSession
) -> PublishingOut:
    """Create or rename Athena's own address."""
    try:
        row = await _publisher(request).publish_athena(body.subdomain, protect=body.protect)
    except (CloudflareError, publish.PublishError, SecretError) as exc:
        raise _failed(exc) from exc
    audit.record(db, user.user.username, "publish.add", "athena", row.hostname)
    return _out(request)


@router.put("/addresses/{hostname}", operation_id="editPublicAddress")
async def edit_address(
    hostname: str, body: AddressIn, request: Request, user: Authed, db: DbSession
) -> PublishingOut:
    """Rename an app's or mapping's address, or change its protection or target."""
    try:
        target = check_target(body.target) if body.target else None
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    try:
        row = await _publisher(request).edit(
            hostname, body.subdomain, protect=body.protect, target=target
        )
    except (CloudflareError, publish.PublishError, SecretError) as exc:
        raise _failed(exc) from exc
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No address {hostname}")
    how = "protected" if row.protected else "open"
    audit.record(db, user.user.username, "publish.edit", hostname, f"{row.hostname}, {how}")
    return _out(request)


@router.delete("/athena/{hostname}", operation_id="removeAthenaAddress")
async def remove_athena_address(
    hostname: str, request: Request, user: Authed, db: DbSession
) -> PublishingOut:
    """Take down an address of Athena's."""
    if request.url.hostname == hostname:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "You're using this address. Open Athena at the new one first"
        )
    try:
        removed = await _publisher(request).remove_athena(hostname)
    except (CloudflareError, publish.PublishError, SecretError) as exc:
        raise _failed(exc) from exc
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Athena doesn't have {hostname}")
    audit.record(db, user.user.username, "publish.remove", "athena", hostname)
    return _out(request)


@router.post("/mappings", operation_id="addPublicMapping")
async def add_mapping(
    body: MappingIn, request: Request, user: Authed, db: DbSession
) -> PublishingOut:
    """Give a local address, an app's or not, its own name on the internet."""
    try:
        target = check_target(body.target)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    try:
        row = await _publisher(request).add_mapping(body.subdomain, target, protect=body.protect)
    except (CloudflareError, publish.PublishError, SecretError) as exc:
        raise _failed(exc) from exc
    how = "protected" if row.protected else "open"
    audit.record(db, user.user.username, "publish.add", target, f"{row.hostname}, {how}")
    return _out(request)


@router.delete("/mappings/{hostname}", operation_id="removePublicMapping")
async def remove_mapping(
    hostname: str, request: Request, user: Authed, db: DbSession
) -> PublishingOut:
    try:
        removed = await _publisher(request).remove_mapping(hostname)
    except (CloudflareError, publish.PublishError, SecretError) as exc:
        raise _failed(exc) from exc
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No mapping for {hostname}")
    audit.record(db, user.user.username, "publish.remove", hostname)
    return _out(request)


@router.put("/apps/{name}", operation_id="publishApp")
async def publish_app(
    name: AppName, body: PublishIn, request: Request, user: Authed, db: DbSession
) -> PublishingOut:
    """Give an app its own address on the internet."""
    if db.exec(select(App).where(App.name == name)).first() is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No app named {name!r}")
    try:
        row = await _publisher(request).publish(name, body.subdomain, protect=body.protect)
    except (CloudflareError, publish.PublishError, SecretError) as exc:
        raise _failed(exc) from exc
    detail = f"{row.hostname}, {'protected' if row.protected else 'open'}"
    audit.record(db, user.user.username, "publish.add", name, detail)
    return _out(request)


@router.delete("/apps/{name}", operation_id="unpublishApp")
async def unpublish_app(
    name: AppName, request: Request, user: Authed, db: DbSession
) -> PublishingOut:
    try:
        removed = await _publisher(request).unpublish(name)
    except (CloudflareError, publish.PublishError, SecretError) as exc:
        raise _failed(exc) from exc
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{name} has no public address")
    audit.record(db, user.user.username, "publish.remove", name)
    return _out(request)
