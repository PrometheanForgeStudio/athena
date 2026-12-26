"""Networks, images, stacks and leftovers (`containers/cleanup.py`)."""

import shutil
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import make_app, signed_in
from fastapi.testclient import TestClient
from test_container_settings import _real_runtime

from athena.api import containers as api_containers
from athena.containers import cleanup, service
from athena.containers.engine import Engine, EngineError
from athena.containers.runtime import Runtime

IMAGE = "sha256:" + "a" * 64
SPARE = "sha256:" + "b" * 64


def container(name: str, image: str, networks: list[str], volumes: list[str]) -> dict[str, Any]:
    return {
        "Id": name * 8,
        "Names": [f"/{name}", f"/other/{name}"],
        "ImageID": image,
        "State": "exited",
        "NetworkSettings": {"Networks": {n: {"IPAddress": ""} for n in networks}},
        "Mounts": [{"Type": "volume", "Name": v} for v in volumes] + [{"Type": "bind"}],
    }


class FakeEngine:
    def __init__(self) -> None:
        self.containers = [
            container("web", IMAGE, ["bridge", "own", "shared"], ["web-data", "common"]),
            container("db", IMAGE, ["shared"], ["common"]),
        ]
        self.removed: list[str] = []
        self.pruned_all = False

    def request(self, method: str, path: str, body: object = None) -> Any:
        if method == "DELETE":
            self.removed.append(path)
            return None
        if path.startswith("/containers/json"):
            return self.containers
        if path == "/containers/web/json":
            return {"Id": "web" * 8}
        if path.startswith("/volumes?"):
            anonymous = {"com.docker.volume.anonymous": ""}
            return {
                "Volumes": [
                    {"Name": "d" * 64, "Labels": None},
                    {"Name": "my-data", "Labels": {}},
                    {"Name": "labelled", "Labels": anonymous},
                ]
            }
        if path == "/networks":
            return [{"Id": "1" * 64, "Name": "shared", "Driver": "bridge", "Scope": "local"}]
        if path.startswith("/networks/"):
            name = path.removeprefix("/networks/")
            if name == "gone":
                raise EngineError("network not found", 404)
            return {
                "Id": "1" * 64,
                "Name": name,
                "IPAM": {"Config": [{"Subnet": "10.1.0.0/24"}]},
            }
        if path == "/images/json" and self.pruned_all:
            return [{"Id": IMAGE, "RepoTags": ["nginx:1"], "Size": 5, "Created": 0}]
        if path == "/images/prune?filters=%7B%22dangling%22%3A%5B%22false%22%5D%7D":
            self.pruned_all = True
            layers = [{"Untagged": "a/b:1"}, {"Deleted": SPARE}, {"Deleted": "layer"}]
            return {"ImagesDeleted": layers, "SpaceReclaimed": 9}
        if path == "/images/json":
            return [
                {"Id": IMAGE, "RepoTags": ["nginx:1"], "Size": 5, "Created": 0},
                {"Id": SPARE, "RepoTags": ["a/b:1", "a/b:2"], "Size": 5, "Created": 0},
            ]
        if path == "/images/prune":
            deleted = [{"Untagged": "x"}, {"Deleted": SPARE}]
            return {"ImagesDeleted": deleted, "SpaceReclaimed": 7}
        raise AssertionError(path)


@pytest.fixture
def web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, FakeEngine]:
    app = make_app(tmp_path)
    app.dependency_overrides[api_containers.get_runtime] = lambda: Runtime("docker", ("docker",))
    engine = FakeEngine()
    monkeypatch.setattr(api_containers, "Engine", lambda runtime: engine)
    return signed_in(TestClient(app)), engine


def test_networks_list_stopped_containers(web: tuple[TestClient, FakeEngine]) -> None:
    client, _ = web
    assert client.get("/api/containers/networks").json()[0]["containers"] == ["db", "web"]
    details = client.get("/api/containers/networks/shared").json()
    assert [c["name"] for c in details["containers"]] == ["db", "web"]
    assert details["subnets"] == [{"subnet": "10.1.0.0/24", "gateway": None}]
    # A network named like a container route is still a network.
    assert client.get("/api/containers/networks/stats").json()["name"] == "stats"
    assert client.get("/api/containers/networks/gone").status_code == 404


def test_a_network_in_use_is_not_removed(web: tuple[TestClient, FakeEngine]) -> None:
    client, engine = web
    refused = client.delete("/api/containers/networks/own")
    assert refused.status_code == 409 and "web" in refused.json()["detail"]
    assert engine.removed == []
    assert client.delete("/api/containers/networks/spare").status_code == 204
    assert engine.removed == ["/networks/spare"]


def test_leftovers_are_only_what_nothing_else_uses(web: tuple[TestClient, FakeEngine]) -> None:
    client, _ = web
    assert client.get("/api/containers/web/leftovers").json() == {
        "volumes": ["web-data"],
        "networks": ["own"],
    }


def test_images(web: tuple[TestClient, FakeEngine]) -> None:
    client, engine = web
    images = client.get("/api/containers/images").json()
    assert {tuple(i["containers"]) for i in images} == {("db", "web"), ()}
    used = client.delete(f"/api/containers/images/{IMAGE}")
    assert used.status_code == 409 and engine.removed == []
    assert client.delete(f"/api/containers/images/{'c' * 64}").status_code == 404
    assert client.delete(f"/api/containers/images/{SPARE}").status_code == 204
    assert engine.removed == ["/images/a/b:1", "/images/a/b:2"]
    assert client.post("/api/containers/images/prune").json() == {"removed": 1, "reclaimed": 7}
    assert client.post("/api/containers/images/pull", json={"image": "-x"}).status_code == 422


def test_pruning_all_unused_images_counts_images_not_layers(
    web: tuple[TestClient, FakeEngine],
) -> None:
    client, engine = web
    res = client.post("/api/containers/images/prune?all=true")
    assert res.json() == {"removed": 1, "reclaimed": 9}
    assert engine.pruned_all


def member(name: str, state: str = "exited", needs: str = "") -> SimpleNamespace:
    labels = {
        service.PROJECT_LABEL: "blog",
        service.SERVICE_LABEL: name,
        service.DEPENDS_LABEL: needs,
    }
    return SimpleNamespace(
        id=name,
        name=name,
        config=SimpleNamespace(labels=labels, image="x"),
        state=SimpleNamespace(status=state, running=False, exit_code=0, started_at=None),
        created=None,
        network_settings=SimpleNamespace(ports={}),
    )


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("start", ["unpause cache", "start db", "start api"]),
        ("stop", ["stop api", "stop migrate", "stop db", "stop cache"]),
    ],
)
def test_stack_action_follows_dependencies(
    monkeypatch: pytest.MonkeyPatch, action: service.Action, expected: list[str]
) -> None:
    found = [
        member("api", needs="migrate:service_completed_successfully:false,cache:service_started"),
        member("cache", state="paused"),
        member("db"),
        member("migrate", needs="db:service_healthy:false"),
    ]
    client = SimpleNamespace(container=SimpleNamespace(list=lambda all: found))
    monkeypatch.setattr(Runtime, "client", lambda self: client)
    seen: list[str] = []

    def act(runtime: Runtime, ref: str, step: str) -> None:
        seen.append(f"{step} {ref}")
        if ref == "db":
            raise service.ContainerError("port taken")

    monkeypatch.setattr(service, "act", act)
    with pytest.raises(service.ContainerError, match="db: port taken"):
        service.stack_action(Runtime("docker", ("docker",)), "blog", action)
    # `migrate` ran once already, and one failure doesn't stop the rest.
    assert seen == expected


def test_prune_leaves_named_volumes(web: tuple[TestClient, FakeEngine]) -> None:
    client, engine = web
    assert client.post("/api/containers/volumes/prune").json() == {"removed": 2}
    assert engine.removed == [f"/volumes/{'d' * 64}", "/volumes/labelled"]


def test_stack_route(web: tuple[TestClient, FakeEngine], monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = web
    found = SimpleNamespace(container=SimpleNamespace(list=lambda all: []))
    monkeypatch.setattr(Runtime, "client", lambda self: found)
    assert client.post("/api/containers/stacks/blog/stop").status_code == 404
    assert client.post("/api/containers/stacks/blog/kill").status_code == 422


@pytest.mark.skipif(
    _real_runtime() is None, reason="set ATHENA_DOCKER_TESTS=1 with a running engine"
)
def test_real_cleanup() -> None:
    rt = _real_runtime()
    assert rt is not None and shutil.which(rt.cli[0])
    engine = Engine(rt)
    name = f"athena-test-{uuid.uuid4().hex[:8]}"

    def docker(*args: str) -> None:
        subprocess.run(rt.command(*args), check=True, capture_output=True)

    try:
        docker("network", "create", name)
        docker("create", "--name", name, "--network", name, "-v", f"{name}:/data", "busybox:1.37")
        found = cleanup.leftovers(engine, name)
        assert found.networks == [name] and found.volumes == [name]
        assert [c.name for c in cleanup.network_details(engine, name).containers] == [name]
        with pytest.raises(EngineError, match="is used by"):
            cleanup.remove_network(engine, name)
        assert any(name in i.containers for i in cleanup.list_images(engine))
        docker("rm", name)
        cleanup.remove_network(engine, name)
    finally:
        for args in (("rm", "-f", name), ("volume", "rm", name), ("network", "rm", name)):
            subprocess.run(rt.command(*args), capture_output=True)
