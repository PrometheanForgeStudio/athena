"""Changing a container's settings touches only what was changed."""

import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import make_app, signed_in
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_recreate import OLD, FakeEngine, inspected

from athena.api import containers as api_containers
from athena.containers import recreate, service, settings
from athena.containers.engine import Engine, EngineError
from athena.containers.runtime import Runtime, RuntimeUnavailableError, runtime_from
from athena.platform.detect import detect


def spec_of(data: dict[str, Any]) -> recreate.ContainerSpec:
    return recreate.read_spec(FakeEngine(data), "web")  # pyright: ignore[reportArgumentType]


def test_read_lists_what_was_set_on_the_container() -> None:
    read = settings.read(spec_of(inspected()))
    assert read.restart_policy == "unless-stopped"
    assert [(e.key, e.value) for e in read.env] == [("TOKEN", "abc")]  # not the image's PATH
    assert read.labels == {"mine": "yes"}
    assert (read.memory, read.cpus, read.user) == (268435456, 0, "1000")


def test_unchanged_values_are_not_applied() -> None:
    spec = spec_of(inspected())
    wanted = settings.ContainerSettingsIn(**settings.read(spec).model_dump())
    assert settings.changed(spec, wanted).model_fields_set == set()


def test_apply_writes_changes_and_clears_conflicting_limits() -> None:
    data = inspected()
    data["HostConfig"].update(MemorySwap=536870912, MemoryReservation=200_000_000, CpuQuota=5000)
    spec = spec_of(data)
    settings.apply(
        spec,
        settings.ContainerSettingsIn(
            env=[settings.EnvVar(key="A", value="b=c")],
            labels={},
            memory=64 * 1024 * 1024,
            cpus=1.5,
            user="",
        ),
    )
    host = spec.host_config
    assert spec.config["Env"] == ["A=b=c"] and spec.config["Labels"] == {}
    assert "User" not in spec.config
    assert (host["Memory"], host["MemorySwap"], host["MemoryReservation"]) == (67108864, 0, 0)
    assert (host["NanoCpus"], host["CpuQuota"]) == (1_500_000_000, 0)
    assert host["Binds"] and host["CapAdd"] == ["NET_ADMIN"]  # everything else stays


@pytest.mark.parametrize(
    "bad",
    [
        {"image": "-x"},
        {"name": "a b"},
        {"memory": 1024},
        {"cpus": -1},
        {"env": [{"key": "A=B", "value": ""}]},
        {"env": [{"key": "A", "value": "1"}, {"key": "A", "value": "2"}]},
        {"labels": {"com.docker.compose.project": "x"}},
    ],
)
def test_invalid_changes_are_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        settings.ContainerSettingsIn(**bad)


@pytest.fixture
def web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, FakeEngine]:
    app = make_app(tmp_path)
    app.dependency_overrides[api_containers.get_runtime] = lambda: Runtime("docker", ("docker",))
    engine = FakeEngine(inspected())
    monkeypatch.setattr(api_containers, "Engine", lambda runtime: engine)
    monkeypatch.setattr(recreate, "SETTLE_SECONDS", 0)
    return signed_in(TestClient(app)), engine


def test_routes(web: tuple[TestClient, FakeEngine]) -> None:
    client, _ = web
    out = client.get("/api/containers/web/settings").json()
    assert out["editable"] and out["settings"]["name"] == "web"

    assert client.patch("/api/containers/web/settings", json={}).status_code == 400
    taken = client.patch("/api/containers/web/settings", json={"name": OLD})
    assert taken.status_code == 409

    response = client.patch("/api/containers/web/settings", json={"env": []})
    assert response.status_code == 202, response.text
    with client.app.state.db.engine.connect() as conn:
        row = conn.exec_driver_sql(
            "SELECT target, detail FROM audit_log WHERE action='container.settings'"
        ).one()
    assert tuple(row) == ("web", "env")  # names of the fields, never values


def test_compose_containers_are_not_editable(web: tuple[TestClient, FakeEngine]) -> None:
    client, engine = web
    engine.data = inspected(Config={"Labels": {"com.docker.compose.project": "blog"}})
    out = client.get("/api/containers/web/settings").json()
    assert out["editable"] is False and "blog" in out["reason"] and out["settings"] is None
    assert client.patch("/api/containers/web/settings", json={"user": "1"}).status_code == 409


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
def test_real_settings_change() -> None:
    rt = _real_runtime()
    assert rt is not None
    engine = Engine(rt)
    name = f"athena-test-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        rt.command(
            "run",
            "-d",
            "--name",
            name,
            "--memory",
            "64m",
            "--env",
            "A=1",
            "busybox:1.37",
            "sleep",
            "300",
        ),
        check=True,
        capture_output=True,
    )
    try:
        change = settings.ContainerSettingsIn(
            env=[settings.EnvVar(key="B", value="2")],
            labels={"mine": "yes"},
            memory=128 * 1024 * 1024,
            cpus=0.5,
            user="1000",
            restart_policy="on-failure",
        )
        recreate.recreate(engine, name, change=lambda spec: settings.apply(spec, change))
        after = settings.read(recreate.read_spec(engine, name))
        assert [(e.key, e.value) for e in after.env] == [("B", "2")]
        assert after.labels == {"mine": "yes"}
        assert (after.memory, after.cpus, after.user) == (134217728, 0.5, "1000")
        assert after.restart_policy == "on-failure"
    finally:
        subprocess.run(rt.command("rm", "-f", name), capture_output=True)


@pytest.mark.parametrize(("swap", "expected"), [(-1, -1), (268435456, 67108864), (536870912, 0)])
def test_a_new_memory_limit_keeps_the_swap_choice(swap: int, expected: int) -> None:
    data = inspected()
    data["HostConfig"]["MemorySwap"] = swap
    spec = spec_of(data)
    settings.apply(spec, settings.ContainerSettingsIn(memory=64 * 1024 * 1024))
    assert spec.host_config["MemorySwap"] == expected


def test_bare_env_entries_and_other_docker_labels_survive() -> None:
    data = inspected()
    data["Config"]["Env"] = ["PATH=/bin", "UNSET_ME"]
    spec = spec_of(data)
    settings.apply(
        spec,
        settings.ContainerSettingsIn(
            env=[settings.EnvVar(key="UNSET_ME", value=""), settings.EnvVar(key="A", value="")],
            labels={"com.docker.desktop.x": "1"},
        ),
    )
    assert spec.config["Env"] == ["UNSET_ME", "A="]
    assert spec.config["Labels"] == {"com.docker.desktop.x": "1"}


# ---------------------------------------------------------------- ports, DNS and mounts


def rich() -> dict[str, Any]:
    data = inspected()
    data["Config"]["Volumes"] = {"/anon": {}}
    data["HostConfig"].update(
        Binds=["/srv/site:/site:ro,z", "C:\\data:/win", "named:/data"],
        Mounts=[
            {"Type": "volume", "Source": "m", "Target": "/m", "VolumeOptions": {"Subpath": "a"}}
        ],
        Tmpfs={"/scratch": "size=64m"},
        VolumesFrom=["other"],
    )
    data["Mounts"] = [{"Type": "volume", "Name": "f3a9", "Destination": "/anon", "RW": True}]
    return data


def test_read_lists_ports_and_every_kind_of_mount() -> None:
    read = settings.read(spec_of(rich()))
    assert [(p.container_port, p.protocol, p.host_port) for p in read.ports] == [
        (80, "tcp", "8080")
    ]
    assert [(m.type, m.source, m.target, m.read_only) for m in read.mounts] == [
        ("bind", "/srv/site", "/site", True),
        ("bind", "C:\\data", "/win", False),
        ("volume", "named", "/data", False),
        ("volume", "f3a9", "/anon", False),
        ("volume", "m", "/m", False),
        ("tmpfs", "", "/scratch", False),
    ]


def test_unchanged_mounts_keep_their_options_and_removed_ones_stay_removed() -> None:
    spec = spec_of(rich())
    mounts = [m for m in settings.read(spec).mounts if m.target not in ("/anon", "/win")]
    mounts.append(settings.Mount(type="bind", source="/srv/new", target="/new", read_only=True))
    settings.apply(spec, settings.ContainerSettingsIn(mounts=mounts))
    host = spec.host_config
    assert host["Binds"] == ["/srv/site:/site:ro,z", "named:/data"]
    assert host["Mounts"] == [
        rich()["HostConfig"]["Mounts"][0],
        {"Type": "bind", "Source": "/srv/new", "Target": "/new", "ReadOnly": True},
    ]
    assert host["Tmpfs"] == {"/scratch": "size=64m"}
    assert spec.config["Volumes"] == {} and host["VolumesFrom"] is None


def test_apply_ports_and_dns() -> None:
    spec = spec_of(inspected())
    ports = [settings.PortBinding(container_port=53, protocol="udp", host_ip="127.0.0.1")]
    settings.apply(spec, settings.ContainerSettingsIn(ports=ports, dns=["1.1.1.1"]))
    assert spec.host_config["PortBindings"] == {"53/udp": [{"HostIp": "127.0.0.1", "HostPort": ""}]}
    assert "53/udp" in spec.config["ExposedPorts"]
    assert spec.host_config["Dns"] == ["1.1.1.1"]


@pytest.mark.parametrize(
    "bad",
    [
        {"ports": [{"container_port": 0}]},
        {"ports": [{"container_port": 80, "host_port": "70000"}]},
        {"ports": [{"container_port": 80, "host_ip": "nope"}]},
        {"ports": [{"container_port": p, "host_port": "8080"} for p in (80, 81)]},
        {"dns": ["example.org"]},
        {"mounts": [{"type": "bind", "source": "relative", "target": "/x"}]},
        {"mounts": [{"type": "volume", "source": "-x", "target": "/x"}]},
        {"mounts": [{"type": "volume", "source": "v", "target": "/"}]},
        {"mounts": [{"type": "volume", "source": "v", "target": t} for t in ("/x", "/x/")]},
    ],
)
def test_invalid_network_and_storage_changes_are_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        settings.ContainerSettingsIn(**bad)


@pytest.mark.parametrize(("method"), ["post", "delete"])
def test_compose_containers_keep_their_networks(
    web: tuple[TestClient, FakeEngine], monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    client, _ = web
    found = SimpleNamespace(project="blog", name="blog-web-1", id="abc")
    monkeypatch.setattr(service, "get_container", lambda rt, ref: found)
    response = getattr(client, method)("/api/containers/blog-web-1/networks/lan")
    assert response.status_code == 409 and "blog" in response.json()["detail"]


@pytest.mark.skipif(
    _real_runtime() is None, reason="set ATHENA_DOCKER_TESTS=1 with a running engine"
)
def test_real_ports_and_mounts_change() -> None:
    rt = _real_runtime()
    assert rt is not None
    engine = Engine(rt)
    name = f"athena-test-{uuid.uuid4().hex[:8]}"

    def docker(*args: str) -> str:
        done = subprocess.run(rt.command(*args), check=True, capture_output=True, text=True)
        return done.stdout.strip()

    volumes: list[str] = []
    try:
        docker(
            "run",
            "-d",
            "--name",
            name,
            "-v",
            "/anon",
            "--tmpfs",
            "/scratch",
            "busybox:1.37",
            "sleep",
            "300",
        )
        volumes.append(docker("inspect", "-f", "{{(index .Mounts 0).Name}}", name))
        docker("exec", name, "sh", "-c", "echo kept > /anon/file")

        def change(wanted: settings.ContainerSettingsIn) -> settings.ContainerSettings:
            recreate.recreate(engine, name, change=lambda s: settings.apply(s, wanted))
            return settings.read(recreate.read_spec(engine, name))

        mounts = settings.read(recreate.read_spec(engine, name)).mounts
        named = settings.Mount(type="volume", source=f"{name}-v", target="/named", read_only=True)
        volumes.append(named.source)
        after = change(
            settings.ContainerSettingsIn(
                mounts=[*mounts, named],
                ports=[settings.PortBinding(container_port=80, host_ip="127.0.0.1")],
                dns=["1.1.1.1"],
            )
        )
        assert {m.target for m in after.mounts} == {"/anon", "/scratch", "/named"}
        assert docker("exec", name, "cat", "/anon/file") == "kept"
        assert after.dns == ["1.1.1.1"] and after.ports[0].host_ip == "127.0.0.1"

        after = change(
            settings.ContainerSettingsIn(
                mounts=[m for m in after.mounts if m.target != "/anon"], ports=[]
            )
        )
        assert {m.target for m in after.mounts} == {"/scratch", "/named"}
        assert after.ports == []
    finally:
        subprocess.run(rt.command("rm", "-f", name), capture_output=True)
        subprocess.run(rt.command("volume", "rm", *volumes), capture_output=True)


def test_folders_inherited_from_another_container_are_listed_and_kept() -> None:
    data = inspected()
    data["HostConfig"].update(Binds=None, VolumesFrom=["donor"])
    data["Mounts"] = [
        {"Type": "bind", "Source": "/srv/shared", "Destination": "/shared", "RW": False}
    ]
    spec = spec_of(data)
    assert spec.host_config["Binds"] == ["/srv/shared:/shared:ro"]
    assert [m.target for m in settings.read(spec).mounts] == ["/shared"]


def test_toggling_read_only_keeps_the_other_options() -> None:
    spec = spec_of(rich())
    mounts = settings.read(spec).mounts
    for m in mounts:
        if m.target in ("/site", "/m", "/scratch"):
            m.read_only = not m.read_only
    settings.apply(spec, settings.ContainerSettingsIn(mounts=mounts))
    host = spec.host_config
    assert host["Binds"][0] == "/srv/site:/site:z"
    assert host["Mounts"][0]["VolumeOptions"] == {"Subpath": "a"}
    assert host["Mounts"][0]["ReadOnly"] is True
    assert host["Tmpfs"] == {"/scratch": "size=64m,ro"}


def test_a_shared_port_range_may_repeat() -> None:
    ports = [{"container_port": p, "host_port": "8000-8005"} for p in (80, 81)]
    assert settings.ContainerSettingsIn(ports=ports).ports


# ---------------------------------------------------------------- create


def test_new_spec_builds_what_was_asked() -> None:
    wanted = settings.CreateContainerIn(
        name="web",
        image="nginx:1.29",
        env=[settings.EnvVar(key="A", value="1")],
        ports=[settings.PortBinding(container_port=80, host_port="8080")],
        mounts=[settings.Mount(type="volume", source="data", target="/data")],
        memory=64 * 1024 * 1024,
        restart_policy="always",
        network="lan",
        start=False,
    )
    spec = settings.new_spec(wanted)
    assert spec.config["Env"] == ["A=1"] and "User" not in spec.config
    assert spec.host_config["NetworkMode"] == "lan" and spec.networks == {"lan": {}}
    assert spec.host_config["Mounts"] == [
        {"Type": "volume", "Target": "/data", "ReadOnly": False, "Source": "data"}
    ]
    assert spec.host_config["PortBindings"]["80/tcp"][0]["HostPort"] == "8080"
    assert spec.host_config["MemorySwap"] == 0 and not spec.running


@pytest.mark.parametrize(
    "bad",
    [
        {"image": "nginx"},
        {"name": "web"},
        {"name": "web", "image": "-x"},
        {"name": "web", "image": "nginx", "network": "container:db"},
        {"name": "web", "image": "nginx", "network": "host", "ports": [{"container_port": 80}]},
    ],
)
def test_invalid_new_containers_are_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        settings.CreateContainerIn(**bad)


def test_a_container_that_cannot_start_is_removed() -> None:
    engine = FakeEngine(inspected(), fail="start")
    spec = settings.new_spec(settings.CreateContainerIn(name="fresh", image="nginx"))
    with pytest.raises(EngineError):
        recreate.create(engine, spec)
    assert "new" not in engine.names
    assert engine.removed == ["/containers/new?force=1&v=1"]


def test_create_route(web: tuple[TestClient, FakeEngine], monkeypatch: pytest.MonkeyPatch) -> None:
    client, engine = web
    request = engine.request

    def slow_request(*args, **kwargs):
        time.sleep(0.2)  # the job must outlive the request that started it
        return request(*args, **kwargs)

    monkeypatch.setattr(engine, "request", slow_request)
    # One event loop for all requests: without `with`, each closes its own and stops the job.
    with client:
        body = {"name": "fresh", "image": "nginx"}
        assert client.post("/api/containers", json={**body, "name": OLD}).status_code == 409
        response = client.post("/api/containers", json=body)
        assert response.status_code == 202, response.text
        assert response.json()["title"] == "Create fresh"
        job_id = response.json()["id"]
        for _ in range(100):
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["status"] != "running":
                break
            time.sleep(0.05)
    assert job["status"] == "succeeded", job
    assert engine.names["new"] == "fresh" and engine.running["new"]
    audit = client.get("/api/audit").text
    assert "container.create" in audit


@pytest.mark.skipif(
    _real_runtime() is None, reason="set ATHENA_DOCKER_TESTS=1 with a running engine"
)
def test_real_create() -> None:
    rt = _real_runtime()
    assert rt is not None
    engine = Engine(rt)
    name = f"athena-test-{uuid.uuid4().hex[:8]}"
    wanted = settings.CreateContainerIn(
        name=name,
        image="busybox:1.37",
        env=[settings.EnvVar(key="A", value="1")],
        labels={"mine": "yes"},
        ports=[settings.PortBinding(container_port=80, host_ip="127.0.0.1")],
        memory=64 * 1024 * 1024,
        start=False,
    )
    try:
        recreate.create(engine, settings.new_spec(wanted))
        made = settings.read(recreate.read_spec(engine, name))
        assert [(e.key, e.value) for e in made.env] == [("A", "1")]
        assert made.labels == {"mine": "yes"} and made.memory == 67108864
        assert made.ports[0].host_ip == "127.0.0.1"
    finally:
        subprocess.run(rt.command("rm", "-f", "-v", name), capture_output=True)
