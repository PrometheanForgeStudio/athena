"""Networks, images and what a removed container leaves behind.

Read through the Engine API: its container list covers stopped containers too, which
`network inspect` doesn't. Blocking: call from a worker thread.
"""

import contextlib
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel

from athena.containers.engine import Engine, EngineError
from athena.containers.service import (
    NetworkError,
    NetworkNotFoundError,
    NetworkOut,
)

# The engine's own networks: it refuses to remove them.
BUILTIN_NETWORKS = {"bridge", "host", "none", "podman"}
# The name the engine makes up for a volume nobody named.
ANONYMOUS = re.compile(r"[0-9a-f]{64}")


class NetworkMemberOut(BaseModel):
    id: str
    name: str
    state: str
    ip_address: str | None


class SubnetOut(BaseModel):
    subnet: str
    gateway: str | None


class NetworkDetailsOut(BaseModel):
    name: str
    id: str
    driver: str
    scope: str
    internal: bool
    """No way out to other networks."""
    builtin: bool
    subnets: list[SubnetOut]
    containers: list[NetworkMemberOut]
    """Every container set to use it, running or not."""


class LeftoversOut(BaseModel):
    """What only this container uses, so removing it leaves them behind."""

    volumes: list[str]
    networks: list[str]


class ImageOut(BaseModel):
    id: str
    tags: list[str]
    size: int
    created: datetime
    containers: list[str]
    """Names of the containers made from it."""


class ImagePruneOut(BaseModel):
    removed: int
    reclaimed: int
    """Bytes freed."""


def _containers(engine: Engine) -> list[dict[str, Any]]:
    return engine.request("GET", "/containers/json?all=true") or []


def _name(container: dict[str, Any]) -> str:
    # A linked container has extra names like "/other/alias".
    names = [n.lstrip("/") for n in container.get("Names") or []]
    return next((n for n in names if "/" not in n), container["Id"][:12])


def _networks_of(container: dict[str, Any]) -> dict[str, Any]:
    return (container.get("NetworkSettings") or {}).get("Networks") or {}


def _volumes_of(container: dict[str, Any]) -> set[str]:
    return {
        m["Name"]
        for m in container.get("Mounts") or []
        if m.get("Type") == "volume" and m.get("Name")
    }


def list_networks(engine: Engine) -> list[NetworkOut]:
    try:
        networks = engine.request("GET", "/networks") or []
        containers = _containers(engine)
    except EngineError as exc:
        raise NetworkError(str(exc)) from exc
    out = [
        NetworkOut(
            id=n["Id"][:12],
            name=n["Name"],
            driver=n.get("Driver") or "null",
            scope=n.get("Scope") or "local",
            containers=sorted(_name(c) for c in containers if n["Name"] in _networks_of(c)),
        )
        for n in networks
    ]
    return sorted(out, key=lambda n: n.name)


def network_details(engine: Engine, name: str) -> NetworkDetailsOut:
    try:
        found = engine.request("GET", f"/networks/{quote(name, safe='')}")
        containers = _containers(engine)
    except EngineError as exc:
        if exc.status == 404:
            raise NetworkNotFoundError(f"No network {name!r}") from exc
        raise NetworkError(str(exc)) from exc
    members = [
        NetworkMemberOut(
            id=c["Id"],
            name=_name(c),
            state=c.get("State") or "",
            ip_address=_networks_of(c)[found["Name"]].get("IPAddress") or None,
        )
        for c in containers
        if found["Name"] in _networks_of(c)
    ]
    return NetworkDetailsOut(
        name=found["Name"],
        id=found["Id"][:12],
        driver=found.get("Driver") or "null",
        scope=found.get("Scope") or "local",
        internal=bool(found.get("Internal")),
        builtin=found["Name"] in BUILTIN_NETWORKS,
        subnets=[
            SubnetOut(subnet=s["Subnet"], gateway=s.get("Gateway") or None)
            for s in (found.get("IPAM") or {}).get("Config") or []
            if s.get("Subnet")
        ],
        containers=sorted(members, key=lambda m: m.name),
    )


def remove_network(engine: Engine, name: str) -> None:
    """Only one nothing uses: a stopped container still set to use it couldn't start."""
    used = network_details(engine, name).containers
    if used:
        names = ", ".join(m.name for m in used)
        raise EngineError(f"{name} is used by {names}. Disconnect or remove them first.", 409)
    try:
        engine.request("DELETE", f"/networks/{quote(name, safe='')}")
    except EngineError as exc:
        raise NetworkError(str(exc)) from exc


def leftovers(engine: Engine, ref: str) -> LeftoversOut:
    target = engine.request("GET", f"/containers/{quote(ref, safe='')}/json")["Id"]
    containers = _containers(engine)
    mine = [c for c in containers if c["Id"] == target]
    others = [c for c in containers if c["Id"] != target]
    volumes: set[str] = set().union(*(_volumes_of(c) for c in mine))
    networks: set[str] = set().union(*(_networks_of(c) for c in mine))
    return LeftoversOut(
        volumes=sorted(volumes.difference(*(_volumes_of(c) for c in others))),
        networks=sorted(networks.difference(BUILTIN_NETWORKS, *(_networks_of(c) for c in others))),
    )


def prune_volumes(engine: Engine) -> int:
    """Remove unused anonymous volumes and return how many went.

    Not the engine's own prune: Podman and Docker before 23 take named volumes too.
    """
    unused = quote('{"dangling":["true"]}', safe="")
    reply = engine.request("GET", f"/volumes?filters={unused}") or {}
    removed = 0
    for volume in reply.get("Volumes") or []:
        labels = volume.get("Labels") or {}
        name = volume["Name"]
        if "com.docker.volume.anonymous" not in labels and not ANONYMOUS.fullmatch(name):
            continue
        # One taken into use since the list is kept: the engine refuses.
        with contextlib.suppress(EngineError):
            engine.request("DELETE", f"/volumes/{quote(name, safe='')}")
            removed += 1
    return removed


def list_images(engine: Engine) -> list[ImageOut]:
    images = engine.request("GET", "/images/json") or []
    containers = _containers(engine)
    out = [
        ImageOut(
            id=image["Id"],
            tags=sorted(t for t in image.get("RepoTags") or [] if t != "<none>:<none>"),
            size=image.get("Size") or 0,
            created=datetime.fromtimestamp(image.get("Created") or 0, UTC),
            containers=sorted(_name(c) for c in containers if c.get("ImageID") == image["Id"]),
        )
        for image in images
    ]
    return sorted(out, key=lambda i: (not i.tags, i.tags, i.id))


def remove_image(engine: Engine, image_id: str) -> str:
    """Remove the image under all its tags. Returns what it was called."""
    image = next((i for i in list_images(engine) if i.id == image_id), None)
    if image is None:
        raise EngineError("No such image", 404)
    if image.containers:
        # The engine would still untag it, one name at a time.
        names = ", ".join(image.containers)
        raise EngineError(f"The image is used by {names}. Remove them first.", 409)
    for ref in image.tags or [image.id]:
        engine.request("DELETE", f"/images/{quote(ref, safe='/:@')}")
    return ", ".join(image.tags) or image.id


def prune_images(engine: Engine, tagged: bool = False) -> ImagePruneOut:
    """Remove images that no container uses: the untagged ones, or with `tagged` all."""
    if not tagged:
        reply = engine.request("POST", "/images/prune") or {}
        deleted = reply.get("ImagesDeleted") or []
        removed = sum(1 for d in deleted if d.get("Deleted"))
    else:
        # The reply lists every layer and name, so the images are counted around it.
        before = len(engine.request("GET", "/images/json") or [])
        every = quote('{"dangling":["false"]}', safe="")
        reply = engine.request("POST", f"/images/prune?filters={every}") or {}
        removed = max(before - len(engine.request("GET", "/images/json") or []), 0)
    return ImagePruneOut(removed=removed, reclaimed=reply.get("SpaceReclaimed") or 0)
