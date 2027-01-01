"""A Cloudflare subdomain per app, against a faked Cloudflare API."""

import asyncio
import time
from pathlib import Path

import pytest
from conftest import make_app, signed_in
from fastapi.testclient import TestClient
from sqlmodel import Session

from athena.api import publish as api_publish
from athena.db.models import App, PublicHostname
from athena.tunnel import autostart as tunnel_autostart
from athena.tunnel import cloudflare_api, get_provider, servicefiles
from athena.tunnel.base import TunnelStatus
from athena.tunnel.cloudflare_api import CloudflareError
from athena.tunnel.publish import Settings, default_label


class FakeCloudflare:
    def __init__(self) -> None:
        self.records = {"r0": {"id": "r0", "name": "taken.example.com"}}
        self.access: dict[str, dict] = {}
        self.config = {
            "warp-routing": {"enabled": False},
            "ingress": [
                {"hostname": "mine.example.com", "service": "http://localhost:5"},
                {"service": "http_status:404"},
            ],
        }
        self.tunnels = {"home": "t"}
        self.writes: list[str] = []
        self.fail: str | None = None
        self.next = 0

    def call(self, token, method, path, body=None, **query):
        assert token == "cf-api-secret"
        kind = next(
            k
            for k in ("dns_records", "configurations", "access/apps", "cfd_tunnel", "zones")
            if k in path
        )
        if method != "GET":
            if self.fail == kind and method == "POST":
                raise CloudflareError("Cloudflare: not allowed")
            self.writes.append(f"{method} {kind}")
        if kind == "zones":
            zones = [{"id": "z", "name": "example.com"}, {"id": "z2", "name": "other.org"}]
            found = [z for z in zones if query.get("name", z["name"]) == z["name"]]
            return [{**z, "account": {"id": "a"}} for z in found]
        if kind == "cfd_tunnel":
            if path.endswith("/token"):
                return "run-token"
            if method == "POST":
                self.tunnels[body["name"]] = f"t{len(self.tunnels)}"
                return {"id": self.tunnels[body["name"]]}
            return [
                {"id": i, "name": n} for n, i in self.tunnels.items() if query.get("name", n) == n
            ]
        if kind == "configurations":
            if method == "PUT":
                self.config = body["config"]
            return {"source": "cloudflare", "config": self.config}
        store = self.records if kind == "dns_records" else self.access
        if method == "GET":
            return [v for v in store.values() if not query or v["name"] == query["name"]]
        if method == "DELETE":
            del store[path.rsplit("/", 1)[1]]
            return {}
        if method in ("PUT", "PATCH"):
            store[path.rsplit("/", 1)[1]].update(body)
            return {}
        self.next += 1
        store[f"id{self.next}"] = {**body, "id": f"id{self.next}"}
        return store[f"id{self.next}"]

    def hosts(self) -> list[str | None]:
        return [r.get("hostname") for r in self.config["ingress"]]


@pytest.fixture
def cf(monkeypatch: pytest.MonkeyPatch) -> FakeCloudflare:
    fake = FakeCloudflare()
    monkeypatch.setattr(cloudflare_api, "call", fake.call)
    return fake


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(make_app(tmp_path)) as c:
        signed_in(c)
        with Session(c.app.state.db.engine) as session:
            session.add(App(name="hermes", target="http://localhost:9120"))
            session.commit()
        yield c


def set_up(client: TestClient) -> None:
    system = client.get("/api/settings/system").json()
    system["tunnel_enabled"] = True
    assert client.put("/api/settings/system", json=system).status_code == 200
    config = {"quick_tunnel": False, "tunnel_name": "home", "domain": "athena.example.com"}
    body = {"provider": "cloudflare", "config": config}
    assert client.put("/api/tunnel/config", json=body).status_code == 200
    body = {"domain": "Example.com", "emails": ["me@x.io"], "api_token": "cf-api-secret"}
    res = client.put("/api/publish", json=body)
    assert res.status_code == 200, res.text
    assert "cf-api-secret" not in res.text
    assert res.json()["missing"] == []


def publish(client: TestClient, subdomain: str = "hermes", **extra):
    return client.put("/api/publish/apps/hermes", json={"subdomain": subdomain, **extra})


def test_publish_then_remove(client: TestClient, cf: FakeCloudflare) -> None:
    set_up(client)
    body = publish(client).json()
    assert body["apps"] == [
        {
            "app": "hermes",
            "hostname": "hermes.example.com",
            "url": "https://hermes.example.com",
            "protected": True,
            "target": None,
        }
    ]
    assert cf.writes == ["POST access/apps", "PUT configurations", "POST dns_records"]
    assert cf.hosts() == ["mine.example.com", "hermes.example.com", None]
    assert cf.config["warp-routing"] == {"enabled": False}
    record = next(r for r in cf.records.values() if r["name"] == "hermes.example.com")
    assert record["content"] == "t.cfargotunnel.com" and record["proxied"]

    cf.writes.clear()
    assert client.delete("/api/publish/apps/hermes").json()["apps"] == []
    assert cf.writes == ["DELETE dns_records", "PUT configurations", "DELETE access/apps"]
    assert cf.hosts() == ["mine.example.com", None]
    assert list(cf.records) == ["r0"] and cf.access == {}


def test_a_failure_half_way_leaves_nothing(client: TestClient, cf: FakeCloudflare) -> None:
    set_up(client)
    cf.fail = "dns_records"
    res = publish(client)
    assert (res.status_code, res.json()["detail"]) == (502, "Cloudflare: not allowed")
    assert cf.access == {} and cf.hosts() == ["mine.example.com", None]
    assert client.get("/api/publish").json()["apps"] == []


def test_saving_the_tunnel_form_keeps_the_domain(client: TestClient, cf: FakeCloudflare) -> None:
    set_up(client)
    body = {"config": {"quick_tunnel": False, "tunnel_name": "home", "publish_domain": "x.org"}}
    assert client.put("/api/tunnel/config", json=body).status_code == 200
    after = client.get("/api/publish").json()
    assert (after["domain"], after["emails"], after["token_set"]) == (
        "example.com",
        ["me@x.io"],
        True,
    )


def test_refused(client: TestClient, cf: FakeCloudflare) -> None:
    assert publish(client).status_code == 409, "not set up"
    set_up(client)
    for label in ("taken", "mine", "athena", "a.b", "-x", "a b"):
        assert publish(client, label).status_code == 409, label
    assert cf.writes == []
    client.put("/api/publish", json={"emails": []})
    assert publish(client).status_code == 409, "no one could sign in"
    assert publish(client, protect=False).status_code == 200
    assert cf.access == {}
    assert client.put("/api/publish", json={"domain": "other.com"}).status_code == 409


def test_an_uninstalled_app_is_taken_down(client: TestClient, cf: FakeCloudflare) -> None:
    import time

    set_up(client)
    publish(client)
    assert client.delete("/api/apps/custom/hermes").status_code == 204
    deadline = time.monotonic() + 5
    while client.get("/api/publish").json()["apps"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert client.get("/api/publish").json()["apps"] == []
    assert cf.hosts() == ["mine.example.com", None] and list(cf.records) == ["r0"]


def test_only_admins(client: TestClient, cf: FakeCloudflare) -> None:
    with client.app.state.db.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE users SET is_admin = 0")
    assert client.get("/api/publish").status_code == 403
    assert publish(client).status_code == 403
    assert cf.writes == []


def set_up_from_athena(client: TestClient, **body) -> None:
    body = {"domain": "example.com", "api_token": "cf-api-secret", **body}
    res = client.put("/api/publish", json=body)
    assert res.status_code == 200, res.text


def wait_for(client: TestClient, job_id: str) -> dict:
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("job didn't finish")


def create_tunnel(client: TestClient, name: str = "athena-mac") -> dict:
    res = client.post("/api/publish/tunnel", json={"name": name})
    assert res.status_code == 202, res.text
    return wait_for(client, res.json()["id"])


@pytest.fixture
def cloudflared(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """The provider without a binary: what it was started with."""
    started: list[dict] = []
    provider = get_provider("tunnel.cloudflare")

    async def start(job, config):
        started.append(config.provider_config)
        return f"https://{config.provider_config['domain']}"

    monkeypatch.setattr(api_publish, "find_binary", lambda name: "/bin/cloudflared")
    monkeypatch.setattr(provider, "start", start)
    return started


def test_lists_the_domains(client: TestClient, cf: FakeCloudflare) -> None:
    assert client.get("/api/publish/zones").status_code == 409, "no token yet"
    set_up_from_athena(client)
    assert client.get("/api/publish/zones").json() == ["example.com", "other.org"]


def test_the_base_domain_stays_one_level_down(
    client: TestClient, cf: FakeCloudflare, cloudflared: list[dict]
) -> None:
    set_up_from_athena(client, base="Mac", emails=["me@x.io"])
    assert create_tunnel(client)["status"] == "succeeded"
    assert client.get("/api/publish").json()["athena_url"] == "https://athena-mac.example.com"
    res = client.put("/api/publish/apps/hermes", json={"subdomain": "hermes"})
    assert res.status_code == 200, res.text
    assert res.json()["apps"][0]["hostname"] == "hermes-mac.example.com"


def test_changing_the_domain_moves_athena(
    client: TestClient, cf: FakeCloudflare, cloudflared: list
) -> None:
    set_up_from_athena(client)
    assert create_tunnel(client)["status"] == "succeeded"
    set_up_from_athena(client, domain="other.org")
    assert create_tunnel(client)["status"] == "succeeded", "the same tunnel is reused"
    both = ["mine.example.com", "athena.example.com", "athena.other.org", None]
    assert cf.hosts() == both, "the old address works until it's removed"
    out = client.get("/api/publish").json()
    assert out["athena_url"] == "https://athena.other.org"
    assert out["old_athena_urls"] == ["https://athena.example.com"]
    here = client.delete(
        "/api/publish/athena/athena.other.org", headers={"host": "athena.other.org"}
    )
    assert here.status_code in (401, 403, 409), "not while signed in through it"
    assert client.delete("/api/publish/athena/mine.example.com").status_code == 404
    assert client.delete("/api/publish/athena/athena.example.com").status_code == 200
    names = sorted(r["name"] for r in cf.records.values())
    assert names == ["athena.other.org", "taken.example.com"]


def test_setup_leaves_other_peoples_things_alone(
    client: TestClient, cf: FakeCloudflare, cloudflared: list
) -> None:
    set_up_from_athena(client)
    job = create_tunnel(client, "home")
    assert job["status"] == "failed" and "already has a tunnel" in str(job)
    cf.records["r1"] = {"id": "r1", "name": "athena.example.com"}
    job = create_tunnel(client)
    assert job["status"] == "failed" and "didn't make it" in str(job)
    assert list(cf.records) == ["r0", "r1"] and cloudflared == []


def test_a_new_tunnel_takes_the_record_with_it(
    client: TestClient, cf: FakeCloudflare, cloudflared: list
) -> None:
    set_up_from_athena(client)
    assert create_tunnel(client, "one")["status"] == "succeeded"
    assert create_tunnel(client, "two")["status"] == "succeeded"
    record = next(r for r in cf.records.values() if r["name"] == "athena.example.com")
    assert record["content"] == f"{cf.tunnels['two']}.cfargotunnel.com"
    assert create_tunnel(client, "one")["status"] == "succeeded", "both are Athena's"


def test_a_failed_setup_keeps_the_working_tunnel(
    client: TestClient, cf: FakeCloudflare, cloudflared: list
) -> None:
    set_up(client)
    cf.records["r1"] = {"id": "r1", "name": "athena.example.com"}
    before = client.get("/api/settings/system").json()["tunnel_config"]
    assert create_tunnel(client, "new")["status"] == "failed"
    after = client.get("/api/settings/system").json()["tunnel_config"]
    assert after == {**before, "tunnel_ids": cf.tunnels["new"]}
    del cf.records["r1"]
    assert create_tunnel(client, "new")["status"] == "succeeded", "its own tunnel, again"


def test_an_address_can_be_removed_with_remote_access_elsewhere(
    client: TestClient, cf: FakeCloudflare
) -> None:
    set_up(client)
    assert publish(client).status_code == 200
    res = client.put("/api/tunnel/config", json={"provider": "tailscale"})
    assert res.status_code == 200
    assert publish(client).status_code == 409
    assert client.delete("/api/publish/apps/hermes").status_code == 200
    assert cf.access == {} and list(cf.records) == ["r0"]


def switch(client: TestClient, on: bool, **extra):
    return client.put("/api/publish", json={"publish_all": on, **extra})


def add_app(client: TestClient, name: str, port: int = 9121) -> None:
    body = {"name": name, "target": f"http://localhost:{port}"}
    assert client.post("/api/apps/custom", json=body).status_code in (200, 201)


def published(client: TestClient) -> dict[str, tuple[str, bool]]:
    apps = client.get("/api/publish").json()["apps"]
    return {a["app"]: (a["hostname"], a["protected"]) for a in apps}


def test_publish_every_app(client: TestClient, cf: FakeCloudflare) -> None:
    set_up(client)
    add_app(client, "my_wiki")
    assert published(client) == {}, "off by default"
    assert switch(client, True).status_code == 200
    assert published(client) == {
        "hermes": ("hermes.example.com", True),
        "my_wiki": ("my-wiki.example.com", True),
    }

    # Protection applies to what the switch made.
    assert switch(client, True, protect_all=False).status_code == 200
    assert {p for _, p in published(client).values()} == {False}
    assert cf.access == {}

    # One removed by hand stays out, until it's published by hand again.
    assert client.delete("/api/publish/apps/hermes").status_code == 200
    assert switch(client, True).status_code == 200
    assert list(published(client)) == ["my_wiki"]
    assert publish(client, protect=False).status_code == 200

    # Off: only what the switch made goes.
    assert switch(client, False).status_code == 200
    assert list(published(client)) == ["hermes"]
    assert cf.hosts() == ["mine.example.com", "hermes.example.com", None]


def test_publish_every_app_reports_what_it_could_not(
    client: TestClient, cf: FakeCloudflare
) -> None:
    set_up(client)
    cf.records["r1"] = {"id": "r1", "name": "hermes.example.com"}
    add_app(client, "wiki")
    error = switch(client, True).json()["error"]
    assert error.startswith("hermes:") and "didn't make it" in error
    assert list(published(client)) == ["wiki"]


def test_publish_every_app_needs_someone_who_may_sign_in(
    client: TestClient, cf: FakeCloudflare
) -> None:
    set_up(client)
    client.put("/api/publish", json={"emails": []})
    assert switch(client, True).status_code == 409
    assert switch(client, True, protect_all=False).status_code == 200
    assert client.put("/api/publish", json={"protect_all": True}).status_code == 409


def test_setting_up_the_tunnel_publishes_the_apps_at_once(
    client: TestClient, cf: FakeCloudflare, cloudflared: list
) -> None:
    set_up_from_athena(client, emails=["me@x.io"])
    system = client.get("/api/settings/system").json()
    system["tunnel_enabled"] = True
    assert client.put("/api/settings/system", json=system).status_code == 200
    assert switch(client, True).status_code == 200
    assert published(client) == {}, "no tunnel yet"
    assert create_tunnel(client)["status"] == "succeeded"
    assert list(published(client)) == ["hermes"]


def test_apps_left_out_beforehand_are_never_published(
    client: TestClient, cf: FakeCloudflare
) -> None:
    set_up(client)
    add_app(client, "wiki")
    assert switch(client, True, excluded=["hermes"]).status_code == 200
    assert list(published(client)) == ["wiki"]
    assert not any("hermes" in str(w) for w in cf.records.values())


def test_an_email_update_that_fails_does_not_keep_apps_public(
    client: TestClient, cf: FakeCloudflare, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_up(client)
    assert switch(client, True).status_code == 200
    publisher = client.app.state.publisher

    async def broken() -> None:
        raise CloudflareError("Cloudflare: gone")

    monkeypatch.setattr(publisher, "set_emails", broken)
    assert switch(client, False, emails=["other@x.io"]).status_code == 502
    assert published(client) == {}


def test_a_removal_that_fails_is_retried_and_does_not_stop_the_others(
    client: TestClient, cf: FakeCloudflare
) -> None:
    set_up(client)
    add_app(client, "wiki")
    assert switch(client, True, protect_all=False).status_code == 200
    stuck = next(r for r in cf.records.values() if r["name"] == "hermes.example.com")
    real = cf.call

    def call(token, method, path, body=None, **query):
        if method == "DELETE" and path.endswith(stuck["id"]):
            raise CloudflareError("Cloudflare: busy")
        return real(token, method, path, body, **query)

    cf_patch = pytest.MonkeyPatch()
    cf_patch.setattr(cloudflare_api, "call", call)
    res = switch(client, False)
    assert "busy" in res.json()["error"]
    assert list(published(client)) == ["hermes"], "the other one is down"
    assert asyncio.run(client.app.state.publisher.needs_sync())
    cf_patch.undo()
    asyncio.run(client.app.state.publisher.sync())
    assert published(client) == {}


def test_a_half_made_address_is_never_routed(client: TestClient, cf: FakeCloudflare) -> None:
    set_up(client)
    with Session(client.app.state.db.engine) as session:
        session.add(PublicHostname(hostname="hermes.example.com", app_name="hermes"))
        session.commit()
    asyncio.run(client.app.state.publisher.sync())
    assert cf.hosts() == ["mine.example.com", None]
    assert published(client) == {}


def test_nothing_is_published_with_remote_access_off(
    client: TestClient, cf: FakeCloudflare
) -> None:
    set_up(client)
    system = client.get("/api/settings/system").json()
    system["tunnel_enabled"] = False
    assert client.put("/api/settings/system", json=system).status_code == 200
    assert switch(client, True).status_code == 200
    assert published(client) == {}


def access_emails(cf: FakeCloudflare) -> list[list[str]]:
    return [
        [i["email"]["email"] for i in app["policies"][0]["include"]] for app in cf.access.values()
    ]


def test_an_email_taken_off_loses_access_even_if_cloudflare_was_down(
    client: TestClient, cf: FakeCloudflare, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_up(client)
    assert publish(client).status_code == 200
    real = cf.call

    def down(token, method, path, body=None, **query):
        if method == "PUT" and "access/apps" in path:
            raise CloudflareError("Cloudflare: busy")
        return real(token, method, path, body, **query)

    monkeypatch.setattr(cloudflare_api, "call", down)
    assert client.put("/api/publish", json={"emails": ["new@x.io"]}).status_code == 502
    assert access_emails(cf) == [["me@x.io"]]
    publisher = client.app.state.publisher
    assert asyncio.run(publisher.needs_sync())

    monkeypatch.setattr(cloudflare_api, "call", real)
    asyncio.run(publisher.sync())
    assert access_emails(cf) == [["new@x.io"]]
    assert not asyncio.run(publisher.needs_sync())


def test_emails_reach_the_apps_with_another_provider_selected(
    client: TestClient, cf: FakeCloudflare
) -> None:
    set_up(client)
    assert publish(client).status_code == 200
    client.put("/api/tunnel/config", json={"provider": "tailscale"})
    assert client.put("/api/publish", json={"emails": ["new@x.io"]}).status_code == 200
    assert access_emails(cf) == [["new@x.io"]]


def test_the_last_email_cannot_be_removed_while_apps_are_protected(
    client: TestClient, cf: FakeCloudflare
) -> None:
    set_up(client)
    assert publish(client).status_code == 200
    assert client.put("/api/publish", json={"emails": []}).status_code == 409
    assert client.get("/api/publish").json()["emails"] == ["me@x.io"]


def test_what_cloudflare_made_but_never_answered_is_taken_down(
    client: TestClient, cf: FakeCloudflare, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_up(client)
    real = cf.call

    def lose_the_answer(token, method, path, body=None, **query):
        made = real(token, method, path, body, **query)
        if method == "POST" and "dns_records" in path:
            raise CloudflareError("Couldn't reach Cloudflare: timed out")
        return made

    monkeypatch.setattr(cloudflare_api, "call", lose_the_answer)
    assert publish(client).status_code == 502
    assert list(cf.records) == ["r0"] and cf.access == {}
    assert cf.hosts() == ["mine.example.com", None]


def test_a_wildcard_rule_does_not_swallow_the_app(client: TestClient, cf: FakeCloudflare) -> None:
    set_up(client)
    cf.config["ingress"].insert(1, {"hostname": "*.example.com", "service": "http://localhost:6"})
    assert publish(client).status_code == 200
    assert cf.hosts() == ["mine.example.com", "hermes.example.com", "*.example.com", None]


def test_try_again_publishes_what_failed(client: TestClient, cf: FakeCloudflare) -> None:
    set_up(client)
    cf.records["r1"] = {"id": "r1", "name": "hermes.example.com"}
    assert switch(client, True).json()["error"]
    del cf.records["r1"]
    assert not asyncio.run(client.app.state.publisher.needs_sync()), "not on its own"
    out = client.post("/api/publish/sync").json()
    assert out["error"] is None and [a["app"] for a in out["apps"]] == ["hermes"]


@pytest.mark.parametrize(
    ("name", "label"), [("my_wiki", "my-wiki"), ("web_", "web"), ("athena", "athena-app")]
)
def test_automatic_subdomains_are_valid(name: str, label: str) -> None:
    assert default_label(name) == label


@pytest.fixture
def running(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A cloudflared Athena runs: what was done to it."""
    done: list[str] = []
    provider = get_provider("tunnel.cloudflare")

    async def stop(job) -> None:
        done.append("stop")

    def status() -> TunnelStatus:
        return TunnelStatus(running=True, public_url="https://athena.example.com")

    monkeypatch.setattr(provider, "stop", stop)
    monkeypatch.setattr(provider, "status", status)
    monkeypatch.setattr(provider, "service_installed", lambda: False)
    return done


def finished(done: list[str]) -> list[str]:
    deadline = time.monotonic() + 2
    while not done and time.monotonic() < deadline:
        time.sleep(0.02)
    return done


def turn_off(client: TestClient):
    system = client.get("/api/settings/system").json()
    system["tunnel_enabled"] = False
    return client.put("/api/settings/system", json=system)


def test_turning_remote_access_off_stops_the_tunnel(
    client: TestClient, cf: FakeCloudflare, running: list[str]
) -> None:
    set_up(client)
    assert turn_off(client).status_code == 200
    assert finished(running) == ["stop"]


def test_another_provider_stops_the_tunnel(
    client: TestClient, cf: FakeCloudflare, running: list[str]
) -> None:
    set_up(client)
    assert client.put("/api/tunnel/config", json={"provider": "ngrok"}).status_code == 200
    assert finished(running) == ["stop"]


def test_the_tunnel_in_use_cannot_be_swapped_from_inside(
    client: TestClient, cf: FakeCloudflare, running: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_up(client)
    monkeypatch.setattr(tunnel_autostart, "carries", lambda provider, host: True)
    res = client.put("/api/tunnel/config", json={"provider": "ngrok"})
    assert res.status_code == 409 and running == []


def test_the_tunnel_stops_even_if_its_service_cannot_be_removed(
    client: TestClient, cf: FakeCloudflare, running: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused(job, enabled, **kw) -> None:
        raise RuntimeError("Access is denied")

    provider = get_provider("tunnel.cloudflare")
    # Where removing it needs no password; Linux without root refuses instead.
    monkeypatch.setattr(servicefiles, "needs_sudo", lambda: False)
    monkeypatch.setattr(provider, "service_installed", lambda: True)
    monkeypatch.setattr(provider, "configure_service", refused)
    set_up(client)
    assert turn_off(client).status_code == 200
    assert finished(running) == ["stop"]


def test_athenas_own_address_cannot_swap_its_tunnel(client: TestClient, cf: FakeCloudflare) -> None:
    """Also with a service running it, when Athena has no process to ask."""
    set_up(client)
    res = client.put(
        "/api/tunnel/config",
        json={"provider": "ngrok"},
        headers={"host": "athena.example.com"},
    )
    assert res.status_code == 409, res.text


def add_mapping(client: TestClient, subdomain: str = "gateway", **extra):
    body = {"subdomain": subdomain, "target": "http://localhost:8642", **extra}
    return client.post("/api/publish/mappings", json=body)


def test_a_custom_mapping(client: TestClient, cf: FakeCloudflare) -> None:
    set_up(client)
    assert publish(client).status_code == 200
    res = add_mapping(client)
    assert res.status_code == 200, res.text
    assert add_mapping(client, "second").status_code == 200, "more than one"
    mapped = next(a for a in res.json()["apps"] if a["hostname"] == "gateway.example.com")
    assert (mapped["app"], mapped["target"], mapped["protected"]) == (
        "",
        "http://localhost:8642",
        True,
    )
    rule = next(r for r in cf.config["ingress"] if r.get("hostname") == "gateway.example.com")
    assert rule["service"] == "http://localhost:8642"

    asyncio.run(client.app.state.publisher.sync())
    assert len(published_hosts(client)) == 3, "not an app, but it stays"
    assert client.delete("/api/publish/mappings/hermes.example.com").status_code == 404
    for name in ("gateway", "second"):
        assert client.delete(f"/api/publish/mappings/{name}.example.com").status_code == 200
    assert cf.hosts() == ["mine.example.com", "hermes.example.com", None]
    assert len(cf.access) == 1


def test_a_mapping_is_refused(client: TestClient, cf: FakeCloudflare) -> None:
    set_up(client)
    assert add_mapping(client, target="file:///etc/passwd").status_code == 422
    for name in ("taken", "mine", "athena"):
        assert add_mapping(client, name).status_code == 409, name
    assert cf.writes == []


def published_hosts(client: TestClient) -> list[str]:
    return [a["hostname"] for a in client.get("/api/publish").json()["apps"]]


def test_an_address_in_the_retired_format_is_replaced(
    client: TestClient,
    cf: FakeCloudflare,
    cloudflared: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_up_from_athena(client, base="mac", emails=["me@x.io"])
    assert create_tunnel(client)["status"] == "succeeded"
    with monkeypatch.context() as old:
        old.setattr(Settings, "host", lambda s, label: f"{label}.{s.base}.{s.domain}")
        assert switch(client, True).status_code == 200
    apps = client.get("/api/publish").json()["apps"]
    assert "hermes.mac.example.com" in [a["hostname"] for a in apps]

    res = client.post("/api/publish/sync")

    assert res.status_code == 200, res.text
    hosts = [a["hostname"] for a in res.json()["apps"] if a["app"] == "hermes"]
    assert hosts == ["hermes-mac.example.com"]


def athena(client: TestClient, subdomain: str = "athena", **extra):
    return client.put("/api/publish/athena", json={"subdomain": subdomain, **extra})


def by_hand(client: TestClient, host: str) -> None:
    """A tunnel made in Cloudflare's dashboard, with Athena's address only typed in."""
    set_up_from_athena(client, base="mac", emails=["me@x.io"])
    config = {"quick_tunnel": False, "tunnel_name": "home", "api_token": "run", "domain": host}
    system = client.get("/api/settings/system").json()
    system["tunnel_enabled"] = True
    assert client.put("/api/settings/system", json=system).status_code == 200
    body = {"provider": "cloudflare", "config": config}
    assert client.put("/api/tunnel/config", json=body).status_code == 200


def test_athenas_typed_address_is_created(client: TestClient, cf: FakeCloudflare) -> None:
    by_hand(client, "athena-mac.example.com")
    assert client.get("/api/publish").json()["athena_url"] is None

    res = athena(client)

    assert res.status_code == 200, res.text
    assert res.json()["athena_url"] == "https://athena-mac.example.com"
    assert "athena-mac.example.com" in cf.hosts()
    assert [r["name"] for r in cf.records.values()][1:] == ["athena-mac.example.com"]


def test_athenas_record_made_by_hand_is_taken_over(client: TestClient, cf: FakeCloudflare) -> None:
    by_hand(client, "athena-mac.example.com")
    cf.records["own"] = {
        "id": "own",
        "name": "athena-mac.example.com",
        "content": "t.cfargotunnel.com",
    }

    assert athena(client).status_code == 200
    assert set(cf.records) == {"r0", "own"}


def test_athena_is_renamed_protected_and_removed(client: TestClient, cf: FakeCloudflare) -> None:
    by_hand(client, "athena-mac.example.com")
    assert athena(client).status_code == 200

    res = athena(client, "home", protect=True)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["athena_url"] == "https://home-mac.example.com"
    assert body["athena_protected"] is True
    assert body["old_athena_urls"] == ["https://athena-mac.example.com"]

    for host in ("athena-mac.example.com", "home-mac.example.com"):
        assert client.delete(f"/api/publish/athena/{host}").status_code == 200
    assert client.get("/api/publish").json()["athena_host"] == ""
    assert not cf.access and set(cf.records) == {"r0"}


def edit(client: TestClient, host: str, subdomain: str, protect: bool, **extra):
    body = {"subdomain": subdomain, "protect": protect, **extra}
    return client.put(f"/api/publish/addresses/{host}", json=body)


def test_an_apps_address_is_edited(client: TestClient, cf: FakeCloudflare) -> None:
    by_hand(client, "athena-mac.example.com")
    assert publish(client, protect=False).status_code == 200

    res = edit(client, "hermes-mac.example.com", "chat", True)

    assert res.status_code == 200, res.text
    assert [a["hostname"] for a in res.json()["apps"]] == ["chat-mac.example.com"]
    assert "hermes-mac.example.com" not in cf.hosts()
    assert len(cf.access) == 1

    res = edit(client, "chat-mac.example.com", "chat", False)
    assert res.json()["apps"][0]["protected"] is False
    assert not cf.access


def test_a_mappings_target_is_edited(client: TestClient, cf: FakeCloudflare) -> None:
    by_hand(client, "athena-mac.example.com")
    body = {"subdomain": "nas", "target": "http://localhost:5000", "protect": False}
    assert client.post("/api/publish/mappings", json=body).status_code == 200

    res = edit(client, "nas-mac.example.com", "nas", False, target="http://localhost:6000")

    assert res.status_code == 200, res.text
    assert res.json()["apps"][0]["target"] == "http://localhost:6000"
    assert cf.config["ingress"][-2]["service"] == "http://localhost:6000"


def test_a_rename_that_fails_keeps_the_old_address(client: TestClient, cf: FakeCloudflare) -> None:
    by_hand(client, "athena-mac.example.com")
    assert publish(client, protect=False).status_code == 200
    cf.fail = "dns_records"

    assert edit(client, "hermes-mac.example.com", "chat", False).status_code == 502
    assert [a["hostname"] for a in client.get("/api/publish").json()["apps"]] == [
        "hermes-mac.example.com"
    ]


def test_an_existing_tunnel_is_used_when_asked(
    client: TestClient, cf: FakeCloudflare, cloudflared: list[dict]
) -> None:
    set_up_from_athena(client)
    assert client.get("/api/publish/tunnels").json() == ["home"]

    res = client.post("/api/publish/tunnel", json={"name": "home", "existing": True})
    assert res.status_code == 202, res.text
    assert wait_for(client, res.json()["id"])["status"] == "succeeded"

    assert client.get("/api/publish").json()["athena_url"] == "https://athena.example.com"
    assert "mine.example.com" in cf.hosts(), "its other routes are kept"


def test_a_record_deleted_in_cloudflare_is_reported_and_repaired(
    client: TestClient, cf: FakeCloudflare
) -> None:
    by_hand(client, "athena-mac.example.com")
    assert publish(client, protect=False).status_code == 200
    ok = {"hostname": "hermes-mac.example.com", "dns": True, "route": True}
    assert client.get("/api/publish/check").json() == [ok]
    cf.records = {"r0": cf.records["r0"]}
    assert client.get("/api/publish/check").json() == [{**ok, "dns": False}]

    assert client.post("/api/publish/sync").status_code == 200

    assert client.get("/api/publish/check").json() == [ok]


def test_the_last_email_cannot_be_removed_while_athena_is_protected(
    client: TestClient, cf: FakeCloudflare
) -> None:
    by_hand(client, "athena-mac.example.com")
    assert athena(client, protect=True).status_code == 200

    assert client.put("/api/publish", json={"emails": []}).status_code == 409
    assert client.get("/api/publish").json()["emails"] == ["me@x.io"]
