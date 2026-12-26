"""A Cloudflare subdomain per app (docs/design/tunnels.md).

Athena changes only what it made, which the `public_hostnames` table records: the DNS
record, the Access application and the tunnel's rule for that hostname. An app is made
private first (Access), then routed, then named in DNS; it's taken down the other way
round, so a failure half way never leaves it open.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from sqlmodel import Session, select

from athena import audit, system_settings
from athena.db.models import App, PublicHostname
from athena.tunnel import cloudflare_api
from athena.tunnel.autostart import local_ports
from athena.tunnel.cloudflare_api import CloudflareError

log = logging.getLogger(__name__)

LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
DOMAIN = re.compile(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
CATCH_ALL = {"service": "http_status:404"}
CHECK_SECONDS = 60
TOKEN_KEY = "management_token"
"""In `tunnel_config`: the API token. The suffix makes it a stored-encrypted secret."""
ATHENA = "@athena"
"""`app_name` of the row for Athena's own address. No app can have it."""
ATHENA_LABEL = "athena"
MAPPING = "@mapping"
"""`app_name` of a name the admin pointed at a local address themselves (`target`)."""
EMAILS_PENDING = "publish_emails_pending"
"""In `tunnel_config`: the protected apps don't have the current emails yet."""


class PublishError(Exception):
    """It can't be done as asked. The message is for the admin."""


@dataclass(frozen=True)
class Settings:
    domain: str
    emails: list[str]
    token: str
    tunnel_name: str
    athena_host: str
    missing: list[str]
    """What still has to be set up: "tunnel", "domain", "token"."""
    base: str = ""
    """A name under the domain that every address carries, such as `macos`."""
    tunnel_ids: tuple[str, ...] = ()
    """The tunnels Athena made."""
    enabled: bool = False
    """Remote access is on."""
    publish_all: bool = False
    """Give every app with a web page an address."""
    protect_all: bool = True
    """Those addresses ask for an allowed email."""
    excluded: frozenset[str] = frozenset()
    """Apps left out of `publish_all`: their address was removed by hand."""
    emails_pending: bool = False

    def host(self, label: str) -> str:
        """The address `label` gets: one level under the domain, which Cloudflare's free
        certificate covers (`app-macos.example.com`)."""
        return f"{label}{self._suffix()}"

    def _suffix(self) -> str:
        return f"-{self.base}.{self.domain}" if self.base else f".{self.domain}"

    def label_of(self, hostname: str) -> str | None:
        """The label `host` would turn into `hostname`, if it's one of ours."""
        label = hostname.removesuffix(self._suffix())
        return label if label != hostname and LABEL.fullmatch(label) else None


def settings_of(app: FastAPI) -> Settings:
    system = system_settings.load(app.state.settings_file)
    config = system_settings.provider_config(system, app.state.secret_box)
    named = (
        system.tunnel_provider == "cloudflare"
        and not config.get("quick_tunnel", True)
        and bool(config.get("tunnel_name"))
    )
    domain = str(config.get("publish_domain") or "")
    token = str(config.get(TOKEN_KEY) or "")
    needed = (("tunnel", named), ("domain", bool(domain)), ("token", bool(token)))
    return Settings(
        domain=domain,
        emails=[e for e in str(config.get("access_emails") or "").split(",") if e],
        token=token,
        tunnel_name=str(config.get("tunnel_name") or ""),
        athena_host=str(config.get("domain") or "").lower(),
        missing=[name for name, there in needed if not there],
        base=str(config.get("publish_base") or ""),
        enabled=system.tunnel_enabled,
        publish_all=bool(config.get("publish_all")),
        protect_all=not config.get("publish_all_open"),
        excluded=frozenset(n for n in str(config.get("publish_excluded") or "").split(",") if n),
        emails_pending=bool(config.get(EMAILS_PENDING)),
        tunnel_ids=tuple(i for i in str(config.get("tunnel_ids") or "").split(",") if i),
    )


@dataclass(frozen=True)
class Account:
    """Where the API calls go."""

    token: str
    zone: str
    account: str
    tunnel: str
    domain: str = ""

    def zone_of(self, hostname: str) -> str:
        """The zone holding `hostname`: not always the current one, after a domain change."""
        if not self.domain or hostname.endswith(f".{self.domain}"):
            return self.zone
        found = [z for z in zones(self.token) if hostname.endswith(f".{z['name']}")]
        if not found:
            raise PublishError(f"The API token can't see the domain of {hostname} anymore")
        return max(found, key=lambda z: len(z["name"]))["id"]

    def call(self, method: str, path: str, body: dict | None = None, **query: str) -> Any:
        return cloudflare_api.call(self.token, method, path, body, **query)

    @property
    def target(self) -> str:
        return f"{self.tunnel}.cfargotunnel.com"

    def records(self, hostname: str) -> list[dict]:
        path = f"/zones/{self.zone_of(hostname)}/dns_records"
        return self.call("GET", path, name=hostname) or []

    def rules(self) -> tuple[dict, list[dict]]:
        """The tunnel's configuration and its ingress rules."""
        path = f"/accounts/{self.account}/cfd_tunnel/{self.tunnel}/configurations"
        result = self.call("GET", path) or {}
        if result.get("source") == "local":
            raise PublishError(
                "This tunnel is configured by a file on this computer. Use one made in the "
                "Cloudflare dashboard"
            )
        config = result.get("config") or {}
        return config, list(config.get("ingress") or [])

    def add_record(self, hostname: str) -> str:
        """The proxied CNAME that leads `hostname` to the tunnel. Returns its id."""
        path = f"/zones/{self.zone_of(hostname)}/dns_records"
        body = {"type": "CNAME", "proxied": True, "name": hostname, "content": self.target}
        return self.call("POST", path, body)["id"]

    def retarget(self, hostname: str, record_id: str) -> None:
        """Point Athena's own record at this tunnel, after the tunnel changed."""
        record = next((r for r in self.records(hostname) if r["id"] == record_id), None)
        if record is not None and record.get("content") != self.target:
            path = f"/zones/{self.zone_of(hostname)}/dns_records/{record_id}"
            self.call("PATCH", path, {"content": self.target})

    def set_rule(self, hostname: str, service: str | None) -> None:
        """Route `hostname` to `service`, or drop its rule. Other rules are kept."""
        config, rules = self.rules()
        old = [r for r in rules if r.get("hostname") == hostname]
        if service is None and not old:
            return
        unchanged = len(old) == 1 and old[0].get("service") == service
        if unchanged and not any(_covers(r, hostname) for r in rules[: rules.index(old[0])]):
            return
        rest = [r for r in rules if r.get("hostname") != hostname]
        last = rest.pop() if rest and not rest[-1].get("hostname") else CATCH_ALL
        if service is not None:
            # Rules match top-down, so a wildcard above it would take its visitors.
            at = next((i for i, r in enumerate(rest) if _covers(r, hostname)), len(rest))
            rest.insert(at, {"hostname": hostname, "service": service})
        path = f"/accounts/{self.account}/cfd_tunnel/{self.tunnel}/configurations"
        self.call("PUT", path, {"config": {**config, "ingress": [*rest, last]}})


def _covers(rule: dict, hostname: str) -> bool:
    """Whether `rule` is a wildcard that would match `hostname`."""
    pattern = str(rule.get("hostname") or "")
    return pattern.startswith("*.") and hostname.endswith(pattern[1:])


def zones(token: str) -> list[dict]:
    """The domains the API token can see."""
    found: list[dict] = []
    for page in range(1, 21):
        batch = cloudflare_api.call(token, "GET", "/zones", per_page="50", page=str(page)) or []
        found += batch
        if len(batch) < 50:
            break
    return found


def zone_for(settings: Settings) -> tuple[str, str]:
    """(zone id, account id) of the chosen domain."""
    found = cloudflare_api.call(settings.token, "GET", "/zones", name=settings.domain)
    if not found:
        raise PublishError(f"The API token can't see the domain {settings.domain}")
    return found[0]["id"], found[0]["account"]["id"]


def find_tunnel(token: str, account: str, name: str) -> str | None:
    found = cloudflare_api.call(
        token, "GET", f"/accounts/{account}/cfd_tunnel", name=name, is_deleted="false"
    )
    return found[0]["id"] if found else None


def tunnels(settings: Settings) -> list[str]:
    """The account's tunnels, by name."""
    _, account = zone_for(settings)
    path = f"/accounts/{account}/cfd_tunnel"
    found = cloudflare_api.call(settings.token, "GET", path, is_deleted="false", per_page="100")
    return sorted(t["name"] for t in found or [])


def connect(settings: Settings, *, cleanup: bool = False) -> Account:
    """`cleanup`: taking addresses down works with another provider selected too."""
    able = cleanup and settings.token and settings.domain and settings.tunnel_name
    if settings.missing and not able:
        raise PublishError(f"Set up first: {', '.join(settings.missing)}")
    zone, account = zone_for(settings)
    tunnel = find_tunnel(settings.token, account, settings.tunnel_name)
    if not tunnel:
        raise PublishError(f"There is no tunnel named {settings.tunnel_name}")
    return Account(settings.token, zone, account, tunnel, settings.domain)


def _access_name(hostname: str) -> str:
    return f"Athena: {hostname}"


def _access_body(hostname: str, emails: list[str]) -> dict:
    return {
        "name": _access_name(hostname),
        "type": "self_hosted",
        "domain": hostname,
        "policies": [
            {
                "name": "Athena: allowed emails",
                "decision": "allow",
                "include": [{"email": {"email": email}} for email in emails],
            }
        ],
    }


def default_label(name: str) -> str:
    """The subdomain `publish_all` gives an app."""
    label = name.replace("_", "-").strip("-")[:63].rstrip("-")
    # Athena's own name is taken.
    return f"{label}-app" if label == ATHENA_LABEL else label


class Publisher:
    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self.lock = asyncio.Lock()
        self.error: str | None = None
        self._tasks: set[asyncio.Task] = set()
        self._failed: dict[str, str] = {}
        """App -> why `publish_all` couldn't publish it. Tried again on the next sync."""

    # ------------------------------------------------------------ rows

    def rows(self) -> list[PublicHostname]:
        with Session(self._app.state.db.engine) as session:
            return list(session.exec(select(PublicHostname).order_by(PublicHostname.app_name)))

    def _save(self, row: PublicHostname) -> None:
        with Session(self._app.state.db.engine, expire_on_commit=False) as session:
            session.merge(row)
            session.commit()

    def _delete(self, hostname: str) -> None:
        with Session(self._app.state.db.engine) as session:
            if row := session.get(PublicHostname, hostname):
                session.delete(row)
                session.commit()

    async def _upstream(self, name: str) -> str | None:
        routes = await self._app.state.caddy.app_routes()
        return next((r.upstream for r in routes if r.app.name == name), None)

    # ------------------------------------------------------------ changes

    async def publish(self, name: str, subdomain: str, *, protect: bool) -> PublicHostname:
        async with self.lock:
            row = await self._publish(name, subdomain, protect=protect)
            self._exclude(remove={name})
            self._failed.pop(name, None)
            return row

    async def add_mapping(self, subdomain: str, target: str, *, protect: bool) -> PublicHostname:
        """Publish a local address that needn't be an app."""
        async with self.lock:
            return await self._publish(MAPPING, subdomain, protect=protect, target=target)

    async def remove_mapping(self, hostname: str) -> bool:
        async with self.lock:
            settings = settings_of(self._app)
            row = next(
                (r for r in self.rows() if r.app_name == MAPPING and r.hostname == hostname), None
            )
            if row is None:
                return False
            account = await asyncio.to_thread(connect, settings, cleanup=True)
            await asyncio.to_thread(self._remove, account, row)
            return True

    async def _publish(
        self,
        name: str,
        subdomain: str,
        *,
        protect: bool,
        auto: bool = False,
        target: str | None = None,
        replacing: str | None = None,
    ) -> PublicHostname:
        """`replacing`: the address this one takes over from, when it's renamed."""
        settings = settings_of(self._app)
        hostname = self._hostname(settings, subdomain)
        label = subdomain.strip().lower()
        if hostname == settings.athena_host or label == ATHENA_LABEL:
            raise PublishError(f"{hostname} is Athena's own address")
        if protect and not settings.emails:
            raise PublishError("Add the emails that may sign in, or turn protection off")
        rows = self.rows()
        if any(r.hostname == hostname for r in rows):
            raise PublishError(f"{hostname} is already in use")
        if target is None and any(r.app_name == name and r.hostname != replacing for r in rows):
            raise PublishError(f"{name} already has a public address. Remove it first")
        upstream = target or await self._upstream(name)
        if upstream is None:
            raise PublishError(f"{name} isn't running, or has no web port")
        account = await asyncio.to_thread(connect, settings)
        await asyncio.to_thread(self._check_free, account, hostname)
        row = PublicHostname(
            hostname=hostname, app_name=name, protected=protect, auto=auto, target=target
        )
        self._save(row)  # before anything is made, so a failure can be undone
        try:
            await asyncio.to_thread(self._create, account, row, upstream, settings.emails)
        except (CloudflareError, PublishError):
            try:
                await asyncio.to_thread(self._remove, account, row)
            except (CloudflareError, PublishError):
                log.warning("Couldn't undo publishing %s", hostname, exc_info=True)
            raise
        return row

    @staticmethod
    def _hostname(settings: Settings, subdomain: str) -> str:
        label = subdomain.strip().lower()
        if not LABEL.fullmatch(label):
            raise PublishError("Use one name: letters, digits and dashes")
        hostname = settings.host(label)
        if len(hostname.split(".", 1)[0]) > 63:
            raise PublishError(f"{hostname} is too long. Use a shorter name")
        return hostname

    async def edit(
        self, hostname: str, subdomain: str, *, protect: bool, target: str | None = None
    ) -> PublicHostname | None:
        """Rename an app's or mapping's address, or change who may open it and, for a
        mapping, where it leads. A new name is made before the old one is removed."""
        async with self.lock:
            settings = settings_of(self._app)
            row = next(
                (r for r in self.rows() if r.hostname == hostname and r.app_name != ATHENA), None
            )
            if row is None:
                return None
            mapping = row.app_name == MAPPING
            target = (target or row.target) if mapping else None
            new = self._hostname(settings, subdomain)
            if new != hostname:
                made = await self._publish(
                    row.app_name, subdomain, protect=protect, target=target, replacing=hostname
                )
                account = await asyncio.to_thread(connect, settings, cleanup=True)
                await asyncio.to_thread(self._remove, account, row)
                return made
            if protect and not settings.emails:
                raise PublishError("Add the emails that may sign in, or turn protection off")
            account = await asyncio.to_thread(connect, settings)
            await asyncio.to_thread(self._protect, account, row, protect, settings.emails)
            if mapping and target != row.target:
                await asyncio.to_thread(account.set_rule, hostname, target)
                row.target = target
            row.auto = False  # edited by hand: "publish every app" leaves it alone
            self._save(row)
            return row

    def _protect(
        self, account: Account, row: PublicHostname, protect: bool, emails: list[str]
    ) -> None:
        """Put Cloudflare Access in front of an address, or take it away."""
        if protect == row.protected:
            return
        if protect:
            made = account.call(
                "POST",
                f"/accounts/{account.account}/access/apps",
                _access_body(row.hostname, emails),
            )
            row.access_id = made["id"]
        else:
            self._remove_access(account, row)
            row.access_id = None
        row.protected = protect
        self._save(row)

    async def publish_athena(self, subdomain: str, *, protect: bool) -> PublicHostname:
        """Give Athena the address `subdomain`, on the tunnel that's set up. Earlier ones
        stay until removed: they may be how the admin got here."""
        async with self.lock:
            settings = settings_of(self._app)
            hostname = self._hostname(settings, subdomain)
            if protect and not settings.emails:
                raise PublishError("Add the emails that may sign in, or turn protection off")
            rows = self.rows()
            current = next((r for r in rows if r.hostname == hostname), None)
            if current is not None and current.app_name != ATHENA:
                raise PublishError(f"{hostname} is already in use")
            account = await asyncio.to_thread(connect, settings)
            row = await asyncio.to_thread(
                self._publish_athena, account, hostname, current, settings.athena_host
            )
            await asyncio.to_thread(self._protect, account, row, protect, settings.emails)
            self._set_athena_host(hostname)
            return row

    def _set_athena_host(self, hostname: str) -> None:
        store = self._app.state.settings_file
        system = system_settings.load(store)
        system.tunnel_config = {**system.tunnel_config, "domain": hostname}
        system_settings.save(store, system)

    def _check_free(self, account: Account, hostname: str) -> None:
        _, rules = account.rules()
        if account.records(hostname) or any(r.get("hostname") == hostname for r in rules):
            raise PublishError(
                f"{hostname} already exists in Cloudflare, and Athena didn't make it"
            )

    def _athena_url(self) -> str:
        """Where the tunnel reaches Athena on this computer."""
        settings = system_settings.load(self._app.state.settings_file)
        ports = local_ports(self._app, settings.model_copy(update={"tunnel_ports": {}}))
        return f"http://127.0.0.1:{ports['']}"

    async def setup_tunnel(
        self, name: str, log_line: Callable[[str], Awaitable[None]], *, existing: bool = False
    ) -> str:
        """Make the tunnel `name` (or reuse one Athena made, or with `existing` any one in
        the account) and give Athena its address on it. Returns Athena's URL.

        The tunnel settings are saved last, so a failure leaves the working tunnel as it
        was. Athena's earlier addresses stay until the admin removes them: the new one may
        not work (a certificate, say), and they may be how the admin got here."""
        async with self.lock:
            settings = settings_of(self._app)
            if not settings.token or not settings.domain:
                raise PublishError("Save the API token and choose a domain first")
            rows = self.rows()
            # Athena keeps the name the admin gave it.
            mine = any(r.app_name == ATHENA and r.hostname == settings.athena_host for r in rows)
            label = settings.label_of(settings.athena_host) if mine else None
            hostname = settings.host(label or ATHENA_LABEL)
            if len(hostname.split(".", 1)[0]) > 63:
                raise PublishError(f"{hostname} is too long. Use a shorter base domain")
            current = next((r for r in rows if r.hostname == hostname), None)
            if current is not None and current.app_name != ATHENA:
                raise PublishError(f"{hostname} is already in use by {current.app_name}")
            if name != settings.tunnel_name and any(r.app_name != ATHENA for r in rows):
                raise PublishError("Remove the apps' public addresses before changing the tunnel")
            zone, owner = await asyncio.to_thread(zone_for, settings)
            tunnel, run_token = await self._tunnel(settings, owner, name, log_line, existing)
            account = Account(settings.token, zone, owner, tunnel, settings.domain)
            await asyncio.to_thread(
                self._publish_athena, account, hostname, current, settings.athena_host
            )
            self._store_tunnel(name, run_token, hostname)
            for old in rows:
                if old.app_name == ATHENA and old.hostname != hostname and old.record_id:
                    try:
                        await asyncio.to_thread(self._follow, account, old, self._athena_url())
                    except (CloudflareError, PublishError) as exc:
                        await log_line(f"Couldn't move {old.hostname} to this tunnel: {exc}")
        await log_line(f"Athena's address: https://{hostname}")
        return f"https://{hostname}"

    async def _tunnel(
        self,
        settings: Settings,
        owner: str,
        name: str,
        log_line: Callable[[str], Awaitable[None]],
        existing: bool,
    ) -> tuple[str, str]:
        """(tunnel id, run token)."""
        tunnel = await asyncio.to_thread(find_tunnel, settings.token, owner, name)
        path = f"/accounts/{owner}/cfd_tunnel"
        if tunnel is None and existing:
            raise PublishError(f"There is no tunnel named {name}")
        if tunnel is None:
            await log_line(f"Creating the tunnel {name}")
            made = await asyncio.to_thread(
                cloudflare_api.call,
                settings.token,
                "POST",
                path,
                {"name": name, "config_src": "cloudflare"},
            )
            tunnel = made["id"]
            # At once: a retry must know this tunnel is Athena's.
            self._remember_tunnel(tunnel)
        elif tunnel not in settings.tunnel_ids:
            if not existing:
                raise PublishError(
                    f"Your account already has a tunnel named {name}. Choose it from the list"
                )
            self._remember_tunnel(tunnel)
        run_token = await asyncio.to_thread(
            cloudflare_api.call, settings.token, "GET", f"{path}/{tunnel}/token"
        )
        return tunnel, run_token

    def _publish_athena(
        self, account: Account, hostname: str, current: PublicHostname | None, typed: str
    ) -> PublicHostname:
        """`typed`: the address stored for Athena, which the admin may have set up by hand.
        What already leads to this tunnel under it is taken over."""
        if current is not None and current.record_id:
            self._follow(account, current, self._athena_url())
            return current
        record_id = None
        if current is None:
            records = account.records(hostname) if hostname == typed else []
            if records and all(r.get("content") == account.target for r in records):
                record_id = records[0]["id"]
            elif hostname != typed or records:
                self._check_free(account, hostname)
        row = PublicHostname(
            hostname=hostname, app_name=ATHENA, protected=False, record_id=record_id
        )
        self._save(row)
        if record_id:
            account.set_rule(hostname, self._athena_url())
            return row
        try:
            self._create(account, row, self._athena_url(), [])
        except (CloudflareError, PublishError):
            try:
                self._remove(account, row)
            except (CloudflareError, PublishError):
                log.warning("Couldn't undo publishing %s", hostname, exc_info=True)
            raise
        return row

    def _follow(self, account: Account, row: PublicHostname, upstream: str) -> None:
        """Keep the rule and the record of an address Athena made on the current tunnel,
        making the record again if it was deleted."""
        account.set_rule(row.hostname, upstream)
        if not row.record_id:
            return
        if account.records(row.hostname):
            account.retarget(row.hostname, row.record_id)
        else:
            row.record_id = account.add_record(row.hostname)
            self._save(row)

    async def check(self) -> list[tuple[str, bool, bool]]:
        """Per address: (hostname, its DNS record leads to the tunnel, the tunnel routes
        it), as Cloudflare says now rather than as Athena remembers it."""
        rows = self.rows()
        if not rows:
            return []
        account = await asyncio.to_thread(connect, settings_of(self._app), cleanup=True)

        def look() -> list[tuple[str, bool, bool]]:
            _, rules = account.rules()
            routed = {r.get("hostname") for r in rules}
            return [
                (
                    row.hostname,
                    any(r.get("content") == account.target for r in account.records(row.hostname)),
                    row.hostname in routed,
                )
                for row in rows
            ]

        return await asyncio.to_thread(look)

    async def remove_athena(self, hostname: str) -> bool:
        """Take down an address of Athena's."""
        async with self.lock:
            settings = settings_of(self._app)
            row = next(
                (r for r in self.rows() if r.app_name == ATHENA and r.hostname == hostname), None
            )
            if row is None:
                return False
            account = await asyncio.to_thread(connect, settings, cleanup=True)
            await asyncio.to_thread(self._remove, account, row)
            if hostname == settings.athena_host:
                self._set_athena_host("")
            return True

    def _remember_tunnel(self, tunnel_id: str) -> None:
        store = self._app.state.settings_file
        system = system_settings.load(store)
        ids = [*settings_of(self._app).tunnel_ids, tunnel_id]
        system.tunnel_config = {**system.tunnel_config, "tunnel_ids": ",".join(ids)}
        system_settings.save(store, system)

    def _store_tunnel(self, name: str, run_token: str, hostname: str) -> None:
        store = self._app.state.settings_file
        system = system_settings.load(store)
        plain = {k: v for k, v in system.tunnel_config.items() if not system_settings.is_secret(k)}
        plain.update(quick_tunnel=False, tunnel_name=name, domain=hostname, api_token=run_token)
        merged = system_settings.merge_tunnel_config(
            system.tunnel_config, plain, self._app.state.secret_box
        )
        system.tunnel_config = merged
        system.tunnel_provider = "cloudflare"
        system.tunnel_enabled = True
        system_settings.save(store, system)

    def _create(
        self, account: Account, row: PublicHostname, upstream: str, emails: list[str]
    ) -> None:
        if row.protected:
            made = account.call(
                "POST",
                f"/accounts/{account.account}/access/apps",
                _access_body(row.hostname, emails),
            )
            row.access_id = made["id"]
            self._save(row)
        account.set_rule(row.hostname, upstream)
        row.record_id = account.add_record(row.hostname)
        self._save(row)

    def _remove(self, account: Account, row: PublicHostname) -> None:
        """Take it down: the name, then the route, and the protection last."""
        zone = account.zone_of(row.hostname)
        for record in account.records(row.hostname):
            # Without an id, Cloudflare may still have made it and the answer got lost.
            # The name was free before, so a record pointing at this tunnel is ours.
            ours = (
                record["id"] == row.record_id
                if row.record_id
                else record.get("content") == account.target
            )
            if ours:
                account.call("DELETE", f"/zones/{zone}/dns_records/{record['id']}")
        account.set_rule(row.hostname, None)
        if row.protected:
            self._remove_access(account, row)
        self._delete(row.hostname)

    def _remove_access(self, account: Account, row: PublicHostname) -> None:
        path = f"/accounts/{account.account}/access/apps"
        try:
            found = account.call("GET", path) or []
        except CloudflareError:
            if row.access_id:
                raise
            # Looking for a lost one only: a token that can't list them made none.
            log.warning("Couldn't check Cloudflare Access for %s", row.hostname, exc_info=True)
            return
        for app in found:
            lost = not row.access_id and app.get("name") == _access_name(row.hostname)
            if app["id"] == row.access_id or lost:
                account.call("DELETE", f"{path}/{app['id']}")

    async def unpublish(self, name: str) -> bool:
        async with self.lock:
            settings = settings_of(self._app)
            row = next((r for r in self.rows() if r.app_name == name), None)
            if row is None:
                return False
            account = await asyncio.to_thread(connect, settings, cleanup=True)
            await asyncio.to_thread(self._remove, account, row)
            if settings.publish_all:
                self._exclude(add={name})  # or the next sync would put it back
            return True

    def _exclude(self, *, add: set[str] | None = None, remove: set[str] | None = None) -> None:
        before = settings_of(self._app).excluded
        after = (before | (add or set())) - (remove or set())
        if after != before:
            self.set_excluded(after)

    def set_excluded(self, names: set[str] | frozenset[str]) -> None:
        store = self._app.state.settings_file
        system = system_settings.load(store)
        system.tunnel_config = {**system.tunnel_config, "publish_excluded": ",".join(sorted(names))}
        system_settings.save(store, system)

    # ------------------------------------------------------------ every app

    def _audit(self, action: str, target: str, detail: str) -> None:
        with Session(self._app.state.db.engine) as session:
            audit.record(session, "athena", action, target, detail)

    def app_names(self) -> list[str]:
        with Session(self._app.state.db.engine) as session:
            names = session.exec(select(App.name)).all()
        # One published by hand isn't the switch's to leave in or out.
        by_hand = {r.app_name for r in self.rows() if not r.auto}
        return sorted(set(names) - by_hand)

    async def pending(self) -> list[str]:
        """Apps `publish_all` should give an address and hasn't yet."""
        settings = settings_of(self._app)
        if not (settings.publish_all and settings.enabled) or settings.missing:
            return []
        taken = {r.app_name for r in self.rows()} | settings.excluded
        routes = await self._app.state.caddy.app_routes()
        return [r.app.name for r in routes if r.upstream and r.web and r.app.name not in taken]

    async def _publish_pending(self) -> None:
        for name in await self.pending():
            # Read each time: the switch may be turned while the others are published.
            settings = settings_of(self._app)
            if not settings.publish_all or name in settings.excluded:
                continue
            try:
                label = default_label(name)
                row = await self._publish(name, label, protect=settings.protect_all, auto=True)
                how = "protected" if row.protected else "open"
                self._audit("publish.add", name, f"{row.hostname}, {how}")
                self._failed.pop(name, None)
            except Exception as exc:
                log.warning("Couldn't publish %s: %s", name, exc)
                self._failed[name] = str(exc)

    @staticmethod
    def _unwanted(row: PublicHostname, settings: Settings) -> bool:
        """An app's address to take down: half made (it may lack its protection), or one
        the switch made that it no longer wants like that."""
        if row.app_name == ATHENA:
            return False
        if row.record_id is None or (row.protected and row.access_id is None):
            return True
        return row.auto and (
            not settings.publish_all
            or row.protected != settings.protect_all
            or row.app_name in settings.excluded
            # Made in the retired `app.base.domain` format: replaced.
            or row.hostname != settings.host(default_label(row.app_name))
        )

    async def needs_sync(self) -> bool:
        """Whether something is left to do: an address to take down that couldn't be, or
        a new app. One that failed to publish waits, so Cloudflare isn't asked forever."""
        settings = settings_of(self._app)
        if not settings.token or not settings.domain:
            return False
        if settings.emails_pending:
            return True
        if any(self._unwanted(r, settings) for r in self.rows()):
            return True
        return bool(set(await self.pending()) - set(self._failed))

    async def run(self) -> None:
        """Retry cleanups and publish new apps (from the app's lifespan)."""
        while True:
            await asyncio.sleep(CHECK_SECONDS)
            try:
                if await self.needs_sync():
                    await self.sync()
            except Exception:
                log.exception("Couldn't update the public addresses")

    async def set_emails(self) -> None:
        """Give the protected apps the emails as they are now. Until every one has them,
        `sync` keeps trying: someone taken off the list must not keep their access."""
        settings = settings_of(self._app)
        if not any(r.access_id for r in self.rows()):
            self._emails_pending(False)
            return
        self._emails_pending(True)
        async with self.lock:
            self._emails_pending(True)  # a sync that held the lock may have cleared it
            # Another provider may be selected: the addresses are protected all the same.
            account = await asyncio.to_thread(connect, settings, cleanup=True)
            await self._apply_emails(account)

    async def _apply_emails(self, account: Account) -> None:
        settings = settings_of(self._app)
        if not settings.emails:
            return
        failed: Exception | None = None
        for row in [r for r in self.rows() if r.access_id]:
            try:
                await asyncio.to_thread(
                    account.call,
                    "PUT",
                    f"/accounts/{account.account}/access/apps/{row.access_id}",
                    _access_body(row.hostname, settings.emails),
                )
            except (CloudflareError, PublishError) as exc:
                failed = exc
        if failed:
            raise failed
        if settings_of(self._app).emails == settings.emails:  # else they changed meanwhile
            self._emails_pending(False)

    def _emails_pending(self, pending: bool) -> None:
        if settings_of(self._app).emails_pending == pending:
            return
        store = self._app.state.settings_file
        system = system_settings.load(store)
        system.tunnel_config = {**system.tunnel_config, EMAILS_PENDING: pending}
        system_settings.save(store, system)

    async def retry(self) -> None:
        """Sync now, also trying again what `publish_all` gave up on until a change."""
        self._failed.clear()
        await self.sync()

    async def sync(self) -> None:
        """Bring Cloudflare in line with the apps and settings: take down the addresses
        that shouldn't be there, follow ports that moved and, with `publish_all`, publish
        the new apps. Never raises: `error` says what's wrong."""
        try:
            settings = settings_of(self._app)
            if not self.rows() and not settings.publish_all:
                self._emails_pending(False)  # no one left to tell
                self.error = None
                return
            errors: dict[str, str] = {}
            async with self.lock:
                settings = settings_of(self._app)
                routes = {r.app.name: r.upstream for r in await self._app.state.caddy.app_routes()}
                if rows := self.rows():
                    account = await asyncio.to_thread(connect, settings, cleanup=True)
                    if settings.emails_pending:
                        try:
                            await self._apply_emails(account)
                        except (CloudflareError, PublishError) as exc:
                            errors["allowed emails"] = str(exc)
                    for row in rows:
                        # One that fails mustn't keep the others up.
                        try:
                            await self._sync_row(account, row, settings, routes)
                        except Exception as exc:
                            log.warning("Couldn't update %s: %s", row.hostname, exc)
                            errors[row.hostname] = str(exc)
                self._exclude(remove=set(settings.excluded - routes.keys()))
                self._failed = {k: v for k, v in self._failed.items() if k in routes}
                await self._publish_pending()
            problems = {**errors, **self._failed}
            self.error = "; ".join(f"{k}: {v}" for k, v in problems.items()) or None
        except Exception as exc:
            log.warning("Couldn't update the public addresses: %s", exc)
            self.error = str(exc)

    async def _sync_row(
        self,
        account: Account,
        row: PublicHostname,
        settings: Settings,
        routes: dict[str, str | None],
    ) -> None:
        if row.app_name == ATHENA:
            await asyncio.to_thread(self._follow, account, row, self._athena_url())
        elif self._unwanted(row, settings) or (not row.target and row.app_name not in routes):
            await asyncio.to_thread(self._remove, account, row)
            self._audit("publish.remove", row.app_name, row.hostname)
        elif upstream := row.target or routes[row.app_name]:
            await asyncio.to_thread(self._follow, account, row, upstream)

    def poke(self) -> None:
        """Sync soon, without waiting for it."""
        task = asyncio.get_running_loop().create_task(self.sync())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
