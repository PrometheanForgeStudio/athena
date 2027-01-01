"""Recreate keeps every setting and the data, and puts the old container back on failure."""

import copy
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from conftest import make_app, signed_in
from fastapi.testclient import TestClient

from athena.api import containers as api_containers
from athena.containers import recreate
from athena.containers.engine import Engine, EngineError
from athena.containers.runtime import Runtime, RuntimeUnavailableError, runtime_from
from athena.containers.service import ContainerError
from athena.platform.detect import detect

OLD = "0123456789ab" + "c" * 52


def inspected(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "Id": OLD,
        "Name": "/web",
        "Image": "sha256:old",
        "State": {"Running": True},
        "Config": {
            "Image": "nginx:1.29",
            "Hostname": OLD[:12],
            "User": "1000",
            "Env": ["PATH=/bin", "TOKEN=abc"],
            "Cmd": ["nginx"],
            "Labels": {"maintainer": "nginx", "mine": "yes"},
            "OpenStdin": True,
        },
        "HostConfig": {
            "NetworkMode": "front",
            "Binds": ["/srv/site:/usr/share/nginx/html:ro"],
            "RestartPolicy": {"Name": "unless-stopped"},
            "Memory": 268435456,
            "CapAdd": ["NET_ADMIN"],
            "Devices": [{"PathOnHost": "/dev/ttyUSB0", "PathInContainer": "/dev/ttyUSB0"}],
            "PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "8080"}]},
        },
        "Mounts": [
            {
                "Type": "bind",
                "Source": "/srv/site",
                "Destination": "/usr/share/nginx/html",
                "RW": False,
            },
            {"Type": "volume", "Name": "f3a9", "Destination": "/var/cache/nginx", "RW": True},
        ],
        "NetworkSettings": {
            "Networks": {
                "back": {"Aliases": ["db"], "IPAddress": "10.0.1.2"},
                "front": {
                    "Aliases": ["web", OLD[:12]],
                    "IPAMConfig": {"IPv4Address": "10.0.0.9"},
                    "IPAddress": "10.0.0.9",
                },
            }
        },
    }
    data.update(overrides)
    return data


class FakeEngine:
    def __init__(self, data: dict[str, Any], fail: str = "", exit_code: int = 0) -> None:
        self.data = data
        self.fail = fail
        self.restarts = 0
        self.stopped = False
        self.exit_code = exit_code
        self.names = {OLD: data["Name"].lstrip("/")}
        self.running = {OLD: data["State"]["Running"]}
        self.created: dict[str, Any] = {}
        self.connected: list[dict[str, Any]] = []
        self.removed: list[str] = []
        self.others: list[dict[str, Any]] = []

    def request(self, method: str, path: str, body: Any = None) -> Any:
        url = urlsplit(path)
        parts = url.path.strip("/").split("/")
        query = parse_qs(url.query)
        ref = parts[1] if len(parts) > 1 else ""
        if ref == "web":
            ref = next((i for i, n in self.names.items() if n == "web"), ref)
        step = parts[-1] if parts[-1] in {"create", "start", "connect", "rename"} else ""
        if step and step == self.fail and (step != "start" or parts[1] == "new"):
            raise EngineError(f"{step} broke", 500)
        if parts == ["containers", "json"]:
            return self.others
        if parts[0] == "images":
            if self.fail == "image":
                raise EngineError("no such image", 404)
            labels = {"maintainer": "nginx"}
            return {"Config": {"Env": ["PATH=/bin"], "Cmd": ["nginx"], "Labels": labels}}
        if parts == ["containers", "create"]:
            self.created = copy.deepcopy(body)
            self.names["new"] = query["name"][0]
            self.running["new"] = False
            return {"Id": "new"}
        if parts[0] == "networks":
            self.connected.append({"network": unquote(parts[1]), **body})
            return None
        if method == "GET":
            if ref not in self.names:
                raise EngineError("no such container", 404)
            found = {**self.data, "Id": ref, "Name": "/" + self.names[ref]}
            if ref == "new":
                state = {"Running": not self.exit_code and not self.stopped, "ExitCode": 0}
                found.update(State=state, RestartCount=self.restarts)
            return found
        if method == "DELETE":
            if self.fail == "delete-new" and ref == "new":
                raise EngineError("removal in progress", 409)
            self.removed.append(path)
            del self.names[ref]
        elif step == "rename":
            if query["name"][0] in self.names.values():
                raise EngineError("name already taken", 409)
            self.names[ref] = query["name"][0]
        else:
            self.running[ref] = parts[2] == "start"
        return None


def run(engine: FakeEngine, image: str | None = None) -> str:
    return recreate.recreate(engine, "web", image, sleep=lambda _: None)  # pyright: ignore[reportArgumentType]


def test_keeps_settings_networks_and_volumes() -> None:
    engine = FakeEngine(inspected())
    assert run(engine, "nginx:1.30") == "new"

    body = engine.created
    host = body["HostConfig"]
    original = inspected()["HostConfig"]
    assert body["Image"] == "nginx:1.30"
    assert {k: host[k] for k in original if k != "Binds"} == {
        k: v for k, v in original.items() if k != "Binds"
    }
    # The anonymous volume is named, so the new container gets the same data.
    assert host["Binds"] == [*original["Binds"], "f3a9:/var/cache/nginx"]
    # The user's settings stay; the image's defaults and the old id hostname don't.
    assert body["User"] == "1000"
    assert body["OpenStdin"] is True
    assert body["Env"] == ["TOKEN=abc"]
    assert body["Labels"] == {"mine": "yes"}
    assert "Cmd" not in body and "Hostname" not in body
    assert body["NetworkingConfig"]["EndpointsConfig"] == {
        "front": {"Aliases": ["web"], "IPAMConfig": {"IPv4Address": "10.0.0.9"}}
    }
    assert engine.connected == [
        {"network": "back", "Container": "new", "EndpointConfig": {"Aliases": ["db"]}}
    ]
    assert engine.names == {"new": "web"}
    assert engine.running["new"]
    assert engine.removed == [f"/containers/{OLD}"]  # without v=1: volumes are kept


def test_a_stopped_container_is_not_started() -> None:
    engine = FakeEngine(inspected(State={"Running": False}))
    run(engine)
    assert engine.running == {OLD: False, "new": False}


@pytest.mark.parametrize(
    ("fail", "exit_code"), [("create", 0), ("connect", 0), ("start", 0), ("", 1)]
)
def test_failure_restores_the_old_container(fail: str, exit_code: int) -> None:
    engine = FakeEngine(inspected(), fail=fail, exit_code=exit_code)
    with pytest.raises(ContainerError, match="web was left as it was"):
        run(engine)
    assert engine.names == {OLD: "web"}
    assert engine.running[OLD] is True
    assert f"/containers/{OLD}" not in engine.removed


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"Config": {"Labels": {"com.docker.compose.project": "blog"}}}, "compose project blog"),
        ({"Config": {"Labels": {"com.docker.swarm.service.id": "x"}}}, "Swarm"),
        ({"HostConfig": {"AutoRemove": True}}, "--rm"),
    ],
)
def test_refuses_what_it_cannot_restore(change: dict[str, Any], message: str) -> None:
    engine = FakeEngine(inspected(**change))
    with pytest.raises(recreate.RecreateRefusedError, match=message):
        run(engine)
    assert engine.names == {OLD: "web"} and engine.running == {OLD: True}


def test_refuses_when_another_container_shares_its_processes() -> None:
    engine = FakeEngine(inspected())
    engine.others = [{"Id": "app", "Names": ["/app"]}]
    original = engine.request

    def request(method: str, path: str, body: Any = None) -> Any:
        if path == "/containers/app/json":
            return {"HostConfig": {"PidMode": f"container:{OLD}"}}
        return original(method, path, body)

    engine.request = request  # type: ignore[method-assign]
    with pytest.raises(recreate.RecreateRefusedError, match="app shares web's"):
        run(engine)


@pytest.mark.parametrize("problem", ["stopped", "restarts"])
def test_a_quiet_exit_or_crash_loop_is_a_failure(problem: str) -> None:
    engine = FakeEngine(inspected())
    setattr(engine, problem, True)
    with pytest.raises(ContainerError, match="web was left as it was"):
        run(engine)
    assert engine.names == {OLD: "web"} and engine.running[OLD]


def test_restore_goes_on_after_a_failed_step() -> None:
    engine = FakeEngine(inspected(), fail="delete-new", exit_code=1)
    with pytest.raises(ContainerError, match="Restoring also failed"):
        run(engine)
    assert engine.running[OLD]  # started even though the new one couldn't be removed


def test_refuses_without_the_current_image() -> None:
    engine = FakeEngine(inspected(), fail="image")
    with pytest.raises(recreate.RecreateRefusedError, match="current image"):
        run(engine)


def test_detached_network_stays_detached_and_derived_macs_are_dropped() -> None:
    data = inspected()
    data["NetworkSettings"]["Networks"] = {
        "back": {"IPAddress": "172.18.0.2", "MacAddress": "02:42:ac:12:00:02"},
        "lan": {"IPAddress": "10.0.0.2", "MacAddress": "aa:bb:cc:dd:ee:ff"},
    }
    spec = recreate.read_spec(FakeEngine(data), "web")  # pyright: ignore[reportArgumentType]
    assert spec.host_config["NetworkMode"] == "back"  # "front" was detached
    assert spec.networks == {"back": {}, "lan": {"MacAddress": "aa:bb:cc:dd:ee:ff"}}


def test_an_own_entrypoint_keeps_its_arguments_and_slashes_match() -> None:
    data = inspected()
    data["Config"]["Entrypoint"] = ["/mine"]
    data["HostConfig"]["Binds"] = ["cache:/var/cache/nginx/"]
    spec = recreate.read_spec(FakeEngine(data), "web")  # pyright: ignore[reportArgumentType]
    assert spec.config["Cmd"] == ["nginx"]
    assert spec.host_config["Binds"] == ["cache:/var/cache/nginx/"]


def test_actions_are_refused_while_recreating(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.dependency_overrides[api_containers.get_runtime] = lambda: Runtime("docker", ("docker",))
    client = signed_in(TestClient(app))
    app.state.jobs.get = lambda _: SimpleNamespace(status="running", title="Update web")
    app.state.container_jobs = {"web": "job", OLD: "job"}
    for ref in ("web", OLD[:12]):
        assert client.post(f"/api/containers/{ref}/start").status_code == 409
        assert client.delete(f"/api/containers/{ref}").status_code == 409


def test_route_runs_a_job_and_refuses_compose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = make_app(tmp_path)
    app.dependency_overrides[api_containers.get_runtime] = lambda: Runtime("docker", ("docker",))
    client = signed_in(TestClient(app))
    engine = FakeEngine(inspected())
    monkeypatch.setattr(api_containers, "Engine", lambda runtime: engine)
    monkeypatch.setattr(recreate, "SETTLE_SECONDS", 0)

    response = client.post("/api/containers/web/recreate", json={})
    assert response.status_code == 202, response.text
    assert response.json()["title"] == "Recreate web"

    assert client.post("/api/containers/web/recreate", json={"image": "-x"}).status_code == 422
    engine.data = inspected(Config={"Labels": {"com.docker.compose.project": "blog"}})
    response = client.post("/api/containers/web/update")
    assert response.status_code == 409
    assert "blog" in response.json()["detail"]


# ---------------------------------------------------------------- real engine (opt-in)


def _real_runtime() -> Runtime | None:
    if os.environ.get("ATHENA_DOCKER_TESTS") != "1" or not shutil.which("docker"):
        return None
    try:
        return runtime_from(detect().get("containers"))
    except RuntimeUnavailableError:
        return None


@pytest.mark.skipif(
    _real_runtime() is None, reason="set ATHENA_DOCKER_TESTS=1 with a running engine"
)
def test_real_container_keeps_settings_and_data_and_rolls_back() -> None:
    rt = _real_runtime()
    assert rt is not None
    engine = Engine(rt)
    name = f"athena-test-{uuid.uuid4().hex[:8]}"
    one, two = f"{name}-one", f"{name}-two"

    def docker(*args: str) -> str:
        done = subprocess.run(rt.command(*args), check=True, capture_output=True, text=True)
        return done.stdout.strip()

    try:
        docker("network", "create", one)
        docker("network", "create", two)
        docker(
            "create", "--name", name, "--network", one, "--network-alias", "svc",
            "--restart", "unless-stopped", "--memory", "64m", "--cpus", "0.5",
            "--label", "mine=yes", "--env", "TOKEN=abc", "--cap-add", "NET_ADMIN",
            "--user", "1000", "-v", "/anon", "-p", "127.0.0.1::80",
            "busybox:1.37", "sleep", "300",
        )  # fmt: skip
        docker("network", "connect", two, name)
        docker("start", name)
        docker("exec", "-u", "0", name, "sh", "-c", "echo kept > /anon/file")
        before = recreate.read_spec(engine, name)

        new_id = recreate.recreate(engine, name)

        assert new_id != before.id
        after = recreate.read_spec(engine, name)
        assert after.host_config == before.host_config
        # Recreating keeps the MAC address; some engines then echo it in the deprecated
        # `Config.MacAddress` too.
        after.config.pop("MacAddress", None)
        before.config.pop("MacAddress", None)
        assert after.config == before.config
        # Docker 28 ignores the MAC address on `network connect` (moby/moby#48192), so
        # there only the network named at create time keeps it.
        major = int(docker("version", "--format", "{{.Server.Version}}").split(".")[0])
        kept = [one, two] if major >= 29 else [one]
        assert {n: after.networks[n].get("MacAddress") for n in kept} == {
            n: before.networks[n].get("MacAddress") for n in kept
        }
        assert set(after.networks) == {one, two}
        assert "svc" in after.networks[one]["Aliases"]
        assert after.running
        assert docker("exec", name, "cat", "/anon/file") == "kept"

        # An image that can't start: the container we had comes back.
        with pytest.raises(ContainerError, match="left as it was"):
            recreate.recreate(engine, name, "hello-world:latest")
        restored = recreate.read_spec(engine, name)
        assert restored.id == new_id and restored.running
        assert docker("exec", name, "cat", "/anon/file") == "kept"
        assert docker("ps", "-a", "--filter", f"name={name}", "--format", "{{.Names}}") == name
    finally:
        volumes = subprocess.run(
            rt.command("inspect", "-f", "{{range .Mounts}}{{.Name}} {{end}}", name),
            capture_output=True,
            text=True,
        ).stdout.split()
        for args in (("rm", "-f", name), ("volume", "rm", *volumes), ("network", "rm", one, two)):
            subprocess.run(rt.command(*args), capture_output=True)


def test_a_missing_cli_is_an_engine_error() -> None:
    with pytest.raises(EngineError, match="Couldn't talk"):
        Engine(Runtime("docker", ("athena-no-such-cli",))).request("GET", "/version")


def test_a_container_that_exits_during_the_scan_is_skipped() -> None:
    engine = FakeEngine(inspected())
    engine.others = [{"Id": "gone", "Names": ["/short-lived"]}]  # listed, then removed
    assert recreate.read_spec(engine, "web").name == "web"  # pyright: ignore[reportArgumentType]
