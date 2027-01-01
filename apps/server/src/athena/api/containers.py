"""Containers on the detected runtime. All routes need a session (see main.py)."""

import asyncio
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from athena import audit
from athena.api.elevation import host_password
from athena.api.jobs import SSE_HEADERS
from athena.auth.deps import Authed, DbSession
from athena.containers import cleanup, recreate, service
from athena.containers import settings as container_settings
from athena.containers.engine import Engine, EngineError
from athena.containers.installers import RuntimeOption, options_for, plan_install, run_plan
from athena.containers.runtime import (
    Runtime,
    RuntimeUnavailableError,
    runtime_from,
    start_command,
)
from athena.containers.service import (
    CONTAINER_REF,
    NETWORK_REF,
    VOLUME_REF,
    ContainerDetailsOut,
    ContainerError,
    ContainerNotFoundError,
    ContainerOut,
    ContainerStatsOut,
    NetworkError,
    NetworkNotFoundError,
    NetworkOut,
    VolumeError,
    VolumeNotFoundError,
    VolumeOut,
)
from athena.files.netshare import Elevation
from athena.jobs import Job, JobBody, JobManager, JobOut, run_or_fail
from athena.packages.base import command_env, resolve
from athena.platform.store import CapabilityStore

router = APIRouter(prefix="/containers", tags=["containers"])

ContainerRef = Annotated[str, Path(pattern=CONTAINER_REF, max_length=255)]
NetworkRef = Annotated[str, Path(pattern=NETWORK_REF, max_length=255)]


def _require_admin(user: Authed) -> None:
    if not user.user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can do this")


async def get_runtime(request: Request) -> Runtime:
    store: CapabilityStore = request.app.state.capabilities
    manifest = await store.get()
    try:
        return runtime_from(manifest.get("containers"))
    except RuntimeUnavailableError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


RuntimeDep = Annotated[Runtime, Depends(get_runtime)]

SHORT_ID = re.compile(r"[0-9a-f]{12,}")


def _refuse_if_busy(request: Request, *refs: str) -> None:
    """409 while a recreate is running on any of these names or ids (full or short)."""
    jobs: JobManager = request.app.state.jobs
    for key, job_id in request.app.state.container_jobs.items():
        running = jobs.get(job_id)
        if running is None or running.status != "running":
            continue
        for ref in refs:
            # Only an id can be shortened: a name matches whole.
            if key == ref or (SHORT_ID.fullmatch(ref) and key.startswith(ref)):
                raise HTTPException(
                    status.HTTP_409_CONFLICT, f"Busy: {running.title}. Wait for it."
                )


async def _not_recreating(ref: ContainerRef, request: Request, runtime: RuntimeDep) -> None:
    """Acting on a container mid-recreate could start both copies on the same volumes."""
    if not request.app.state.container_jobs:
        return
    _refuse_if_busy(request, ref)
    with contextlib.suppress(ContainerError):
        found = await asyncio.to_thread(service.get_container, runtime, ref)
        _refuse_if_busy(request, found.name, found.id)


Idle = Depends(_not_recreating)


async def _refuse_compose(runtime: Runtime, ref: str) -> None:
    """The next `compose up` would undo a change made here."""
    found = await _call(service.get_container, runtime, ref)
    if found.project:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{found.name} belongs to the compose project {found.project}. Change it in the "
            "app's compose file instead.",
        )


async def _call(fn, *args):
    """Run a blocking container call in a thread, mapping errors to HTTP."""
    try:
        return await asyncio.to_thread(fn, *args)
    except (ContainerNotFoundError, NetworkNotFoundError, VolumeNotFoundError) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except EngineError as exc:
        code = exc.status if exc.status in (404, 409) else status.HTTP_502_BAD_GATEWAY
        raise HTTPException(code, str(exc)) from exc
    except recreate.RecreateRefusedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (ContainerError, NetworkError, VolumeError) as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc


@router.get("", operation_id="listContainers")
async def list_containers(runtime: RuntimeDep) -> list[ContainerOut]:
    return await _call(service.list_containers, runtime)


# ---------------------------------------------------------------- stats


# ---------------------------------------------------------------- cleanup, stacks and images
# Registered before the /{ref} routes: a network named like one of them must not match it.


@router.get("/networks/{name}", operation_id="getContainerNetworkDetails")
async def get_network_details(
    name: Annotated[str, Path(pattern=NETWORK_REF, max_length=255)], runtime: RuntimeDep
) -> cleanup.NetworkDetailsOut:
    return await _call(cleanup.network_details, Engine(runtime), name)


@router.get("/images", operation_id="listContainerImages")
async def list_images(runtime: RuntimeDep) -> list[cleanup.ImageOut]:
    return await _call(cleanup.list_images, Engine(runtime))


class ImagePullIn(BaseModel):
    image: Annotated[str, Field(pattern=container_settings.IMAGE_REF)]


@router.post(
    "/images/pull", operation_id="pullContainerImage", status_code=status.HTTP_202_ACCEPTED
)
async def pull_image(
    body: ImagePullIn, request: Request, runtime: RuntimeDep, user: Authed, db: DbSession
) -> JobOut:
    """Download an image. Follow the job."""
    _require_admin(user)

    async def run(job: Job) -> None:
        await run_or_fail(job, runtime.command("pull", body.image), f"Pulling {body.image}")

    jobs: JobManager = request.app.state.jobs
    job = jobs.start(f"Pull {body.image}", run)
    audit.record(db, user.user.username, "container.image.pull", body.image)
    return job.out()


@router.post("/images/prune", operation_id="pruneContainerImages")
async def prune_images(
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
    tagged: Annotated[bool, Query(alias="all")] = False,
) -> cleanup.ImagePruneOut:
    """Remove images that no container uses: the untagged ones, or with `all` every one."""
    _require_admin(user)
    result = await _call(cleanup.prune_images, Engine(runtime), tagged)
    detail = f"{result.removed} ({'all unused' if tagged else 'untagged'})"
    audit.record(db, user.user.username, "container.image.prune", detail)
    return result


@router.delete(
    "/images/{image_id}",
    operation_id="deleteContainerImage",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_image(
    image_id: Annotated[str, Path(pattern=r"^(sha256:)?[0-9a-f]{64}$")],
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
) -> None:
    _require_admin(user)
    # Recorded first: with several tags, some can go before one fails.
    audit.record(db, user.user.username, "container.image.delete", image_id)
    await _call(cleanup.remove_image, Engine(runtime), image_id)


@router.post("/stacks/{project}/{action}", operation_id="actOnContainerStack")
async def act_on_stack(
    project: Annotated[str, Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$", max_length=255)],
    action: Literal["start", "stop", "restart"],
    request: Request,
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
) -> list[ContainerOut]:
    """Start, stop or restart every container of a compose project."""
    _require_admin(user)
    for container, *_ in await _call(service.stack_containers, runtime, project):
        _refuse_if_busy(request, container.name, container.id)
    # Recorded first: some containers change even when others fail.
    audit.record(db, user.user.username, f"container.stack.{action}", project)
    return await _call(service.stack_action, runtime, project, action)


@router.get("/{ref}/leftovers", operation_id="getContainerLeftovers")
async def get_leftovers(ref: ContainerRef, runtime: RuntimeDep) -> cleanup.LeftoversOut:
    """Volumes and networks only this container uses."""
    return await _call(cleanup.leftovers, Engine(runtime), ref)


@router.get("/stats", operation_id="listContainerStats")
async def list_container_stats(runtime: RuntimeDep) -> list[ContainerStatsOut]:
    return await _call(service.container_stats, runtime)


@router.get("/{ref}/stats", operation_id="getContainerStats")
async def get_container_stats(ref: ContainerRef, runtime: RuntimeDep) -> list[ContainerStatsOut]:
    return await _call(service.container_stats, runtime, ref)


async def _act(
    ref: str, action: service.Action, runtime: Runtime, user: Authed, db: DbSession
) -> ContainerOut:
    result = await _call(service.act, runtime, ref, action)
    audit.record(db, user.user.username, f"container.{action}", result.name)
    return result


@router.post("/{ref}/start", operation_id="startContainer", dependencies=[Idle])
async def start_container(
    ref: ContainerRef, runtime: RuntimeDep, user: Authed, db: DbSession
) -> ContainerOut:
    return await _act(ref, "start", runtime, user, db)


@router.post("/{ref}/stop", operation_id="stopContainer", dependencies=[Idle])
async def stop_container(
    ref: ContainerRef, runtime: RuntimeDep, user: Authed, db: DbSession
) -> ContainerOut:
    return await _act(ref, "stop", runtime, user, db)


@router.post("/{ref}/restart", operation_id="restartContainer", dependencies=[Idle])
async def restart_container(
    ref: ContainerRef, runtime: RuntimeDep, user: Authed, db: DbSession
) -> ContainerOut:
    return await _act(ref, "restart", runtime, user, db)


@router.post("/{ref}/pause", operation_id="pauseContainer", dependencies=[Idle])
async def pause_container(
    ref: ContainerRef, runtime: RuntimeDep, user: Authed, db: DbSession
) -> ContainerOut:
    """Freeze the container's processes."""
    return await _act(ref, "pause", runtime, user, db)


@router.post("/{ref}/unpause", operation_id="unpauseContainer", dependencies=[Idle])
async def unpause_container(
    ref: ContainerRef, runtime: RuntimeDep, user: Authed, db: DbSession
) -> ContainerOut:
    """Resume a paused container."""
    return await _act(ref, "unpause", runtime, user, db)


@router.post("/{ref}/kill", operation_id="killContainer", dependencies=[Idle])
async def kill_container(
    ref: ContainerRef, runtime: RuntimeDep, user: Authed, db: DbSession
) -> ContainerOut:
    """Stop at once (SIGKILL), without a graceful shutdown."""
    return await _act(ref, "kill", runtime, user, db)


@router.get("/{ref}/details", operation_id="getContainerDetails")
async def get_container_details(ref: ContainerRef, runtime: RuntimeDep) -> ContainerDetailsOut:
    return await _call(service.container_details, runtime, ref)


@router.delete(
    "/{ref}",
    operation_id="removeContainer",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Idle],
)
async def remove_container(
    ref: ContainerRef,
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
    force: bool = False,
) -> None:
    name = (await _call(service.get_container, runtime, ref)).name
    await _call(service.remove, runtime, ref, force)
    audit.record(db, user.user.username, "container.remove", name, "forced" if force else None)


class LogsOut(BaseModel):
    lines: list[str]


@router.get("/{ref}/logs", operation_id="getContainerLogs")
async def get_logs(
    ref: ContainerRef,
    runtime: RuntimeDep,
    tail: Annotated[int, Query(ge=1, le=10_000)] = 200,
) -> LogsOut:
    return LogsOut(lines=await _call(service.logs, runtime, ref, tail))


@router.get(
    "/{ref}/logs/download",
    operation_id="downloadContainerLogs",
    response_class=Response,
    responses={200: {"content": {"text/plain": {}}}},
)
async def download_logs(
    ref: ContainerRef,
    runtime: RuntimeDep,
) -> Response:
    """The container's complete log as a downloadable text file."""
    text = await _call(service.full_logs, runtime, ref)
    return Response(
        text,
        media_type="text/plain",
        headers={"Content-Disposition": f'attachment; filename="{ref}.log"'},
    )


@router.get(
    "/{ref}/logs/stream",
    operation_id="streamContainerLogs",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def stream_logs(
    ref: ContainerRef,
    runtime: RuntimeDep,
    tail: Annotated[int, Query(ge=0, le=10_000)] = 200,
) -> StreamingResponse:
    """Server-Sent Events: one `log` event per line, following new output until disconnect."""
    await _call(service.get_container, runtime, ref)  # 404 before opening the stream
    argv = service.follow_logs_command(runtime, ref, tail)

    async def events() -> AsyncIterator[str]:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            # POSIX: give `docker logs -f` its own process group so killing it doesn't
            # leave orphaned child processes behind (and won't affect the server).
            start_new_session=sys.platform != "win32",
        )
        try:
            assert proc.stdout is not None
            async for raw in proc.stdout:
                line = raw.decode(errors="replace").rstrip("\r\n")
                yield f"event: log\ndata: {json.dumps(line)}\n\n"
            yield "event: end\ndata: {}\n\n"
        finally:
            # The client went away (or the container stopped): kill the whole process group
            # so `docker logs -f` leaves no orphaned children behind.
            if proc.returncode is None:
                if sys.platform == "win32":
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                else:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                await proc.wait()

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)


# ---------------------------------------------------------------- networks


class NetworkCreateIn(BaseModel):
    name: Annotated[str, Field(pattern=NETWORK_REF, min_length=1, max_length=255)]
    driver: str = "bridge"
    subnet: str | None = None


@router.get("/networks", operation_id="listContainerNetworks")
async def list_container_networks(runtime: RuntimeDep) -> list[NetworkOut]:
    return await _call(cleanup.list_networks, Engine(runtime))


@router.post(
    "/networks", operation_id="createContainerNetwork", status_code=status.HTTP_201_CREATED
)
async def create_container_network(
    body: NetworkCreateIn, runtime: RuntimeDep, user: Authed, db: DbSession
) -> NetworkOut:
    _require_admin(user)
    result = await _call(service.create_network, runtime, body.name, body.driver, body.subnet)
    audit.record(db, user.user.username, "container.network.create", result.name)
    return result


@router.delete(
    "/networks/{name}",
    operation_id="deleteContainerNetwork",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_container_network(
    name: Annotated[str, Path(pattern=NETWORK_REF, max_length=255)],
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
) -> None:
    _require_admin(user)
    await _call(cleanup.remove_network, Engine(runtime), name)
    audit.record(db, user.user.username, "container.network.delete", name)


class ContainerNetworksOut(BaseModel):
    networks: list[NetworkOut]
    attached: list[str]


@router.get("/{ref}/networks", operation_id="getContainerNetworks")
async def get_container_networks(ref: ContainerRef, runtime: RuntimeDep) -> ContainerNetworksOut:
    attached = await _call(service.attached_networks, runtime, ref)
    all_nets = await _call(cleanup.list_networks, Engine(runtime))
    return ContainerNetworksOut(networks=all_nets, attached=attached)


@router.post(
    "/{ref}/networks/{name}",
    operation_id="attachContainerNetwork",
    dependencies=[Idle],
    status_code=status.HTTP_204_NO_CONTENT,
)
async def attach_container_network(
    ref: ContainerRef,
    name: Annotated[str, Path(pattern=NETWORK_REF, max_length=255)],
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
) -> None:
    _require_admin(user)
    await _refuse_compose(runtime, ref)
    await _call(service.attach_network, runtime, ref, name)
    audit.record(db, user.user.username, "container.network.attach", f"{ref}->{name}")


@router.delete(
    "/{ref}/networks/{name}",
    operation_id="detachContainerNetwork",
    dependencies=[Idle],
    status_code=status.HTTP_204_NO_CONTENT,
)
async def detach_container_network(
    ref: ContainerRef,
    name: Annotated[str, Path(pattern=NETWORK_REF, max_length=255)],
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
) -> None:
    _require_admin(user)
    await _refuse_compose(runtime, ref)
    await _call(service.detach_network, runtime, ref, name)
    audit.record(db, user.user.username, "container.network.detach", f"{ref}->{name}")


# ---------------------------------------------------------------- volumes


class VolumeCreateIn(BaseModel):
    name: Annotated[str, Field(pattern=VOLUME_REF, min_length=1, max_length=255)]
    driver: str = "local"


@router.get("/volumes", operation_id="listContainerVolumes")
async def list_container_volumes(runtime: RuntimeDep) -> list[VolumeOut]:
    return await _call(service.list_volumes, runtime)


@router.post("/volumes", operation_id="createContainerVolume", status_code=status.HTTP_201_CREATED)
async def create_container_volume(
    body: VolumeCreateIn, runtime: RuntimeDep, user: Authed, db: DbSession
) -> VolumeOut:
    _require_admin(user)
    result = await _call(service.create_volume, runtime, body.name, body.driver)
    audit.record(db, user.user.username, "container.volume.create", result.name)
    return result


@router.delete(
    "/volumes/{name}", operation_id="deleteContainerVolume", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_container_volume(
    name: Annotated[str, Path(pattern=VOLUME_REF, max_length=255)],
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
) -> None:
    _require_admin(user)
    await _call(service.remove_volume, runtime, name)
    audit.record(db, user.user.username, "container.volume.delete", name)


@router.post("/volumes/prune", operation_id="pruneContainerVolumes")
async def prune_container_volumes(runtime: RuntimeDep, user: Authed, db: DbSession) -> dict:
    _require_admin(user)
    count = await _call(cleanup.prune_volumes, Engine(runtime))
    audit.record(db, user.user.username, "container.volume.prune", str(count))
    return {"removed": count}


# ---------------------------------------------------------------- recreate and update


class RecreateIn(BaseModel):
    image: Annotated[str, Field(pattern=container_settings.IMAGE_REF)] | None = None


def _start_job(
    request: Request,
    spec: recreate.ContainerSpec,
    title: str,
    action: str,
    body: JobBody,
    user: Authed,
    db: DbSession,
    detail: str | None = None,
) -> JobOut:
    """Start a job that changes this container; only one runs per container."""
    # A container that's still to be created has no id yet.
    refs = [ref for ref in (spec.name, spec.id) if ref]
    _refuse_if_busy(request, *refs)
    jobs: JobManager = request.app.state.jobs
    job = jobs.start(f"{title} {spec.name}", body)
    # By name and by id: while the job runs, the old container has a spare name.
    busy: dict[str, str] = request.app.state.container_jobs
    busy.update(dict.fromkeys(refs, job.id))
    audit.record(db, user.user.username, f"container.{action}", spec.name, detail)
    return job.out()


async def _pull_and_recreate(
    job: Job,
    runtime: Runtime,
    spec: recreate.ContainerSpec,
    image: str,
    pull: bool,
    change: Callable[[recreate.ContainerSpec], None] | None = None,
) -> str:
    engine = Engine(runtime)
    # A pull that fails stops the job here, with the old container untouched.
    if pull or not await asyncio.to_thread(recreate.image_exists, engine, image):
        platform = ["--platform", spec.platform] if spec.platform else []
        await run_or_fail(job, runtime.command("pull", *platform, image), f"Pulling {image}")
    loop = asyncio.get_running_loop()

    def log(line: str) -> None:
        asyncio.run_coroutine_threadsafe(job.log(line), loop).result()

    return await asyncio.to_thread(recreate.recreate, engine, spec.id, image, log, change=change)


async def _recreate_job(
    request: Request,
    runtime: Runtime,
    ref: str,
    image: str | None,
    action: str,
    user: Authed,
    db: DbSession,
) -> JobOut:
    spec = await _call(recreate.read_spec, Engine(runtime), ref)

    async def body(job: Job) -> None:
        # An update always pulls.
        await _pull_and_recreate(job, runtime, spec, image or spec.image, action == "update")

    return _start_job(request, spec, action.capitalize(), action, body, user, db)


async def _require_free_name(engine: Engine, name: str) -> None:
    try:
        await asyncio.to_thread(engine.request, "GET", f"/containers/{name}/json")
    except EngineError as exc:
        if exc.status != 404:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    else:
        raise HTTPException(status.HTTP_409_CONFLICT, f"A container named {name} already exists")


@router.post("", operation_id="createContainer", status_code=status.HTTP_202_ACCEPTED)
async def create_container(
    body: container_settings.CreateContainerIn,
    request: Request,
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
) -> JobOut:
    """Create a container, pulling its image if needed. Follow the job."""
    _require_admin(user)
    engine = Engine(runtime)
    await _require_free_name(engine, body.name)
    spec = container_settings.new_spec(body)

    async def run(job: Job) -> None:
        if not await asyncio.to_thread(recreate.image_exists, engine, spec.image):
            await run_or_fail(job, runtime.command("pull", spec.image), f"Pulling {spec.image}")
        loop = asyncio.get_running_loop()

        def log(line: str) -> None:
            asyncio.run_coroutine_threadsafe(job.log(line), loop).result()

        await asyncio.to_thread(recreate.create, engine, spec, log)

    return _start_job(request, spec, "Create", "create", run, user, db, spec.image)


@router.get("/{ref}/settings", operation_id="getContainerSettings")
async def get_container_settings(
    ref: ContainerRef, runtime: RuntimeDep
) -> container_settings.ContainerSettingsOut:
    try:
        spec = await asyncio.to_thread(recreate.read_spec, Engine(runtime), ref)
    except recreate.RecreateRefusedError as exc:
        return container_settings.ContainerSettingsOut(editable=False, reason=str(exc))
    except ContainerNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ContainerError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return container_settings.ContainerSettingsOut(
        editable=True, settings=container_settings.read(spec)
    )


@router.patch(
    "/{ref}/settings",
    operation_id="updateContainerSettings",
    status_code=status.HTTP_202_ACCEPTED,
)
async def update_container_settings(
    ref: ContainerRef,
    body: container_settings.ContainerSettingsIn,
    request: Request,
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
) -> JobOut:
    """Change settings. A new name or restart policy applies live; the rest recreates."""
    _require_admin(user)
    engine = Engine(runtime)
    spec = await _call(recreate.read_spec, engine, ref)
    change = container_settings.changed(spec, body)
    fields = set(change.model_fields_set)
    if not fields:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Nothing to change")
    mode = spec.host_config.get("NetworkMode") or ""
    if change.ports and (mode in ("host", "none") or mode.startswith("container:")):
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Ports can't be published with the {mode} network"
        )
    if change.name:
        await _require_free_name(engine, change.name)

    async def apply(job: Job) -> None:
        target = spec.id
        if fields - {"name", "restart_policy"}:
            target = await _pull_and_recreate(
                job,
                runtime,
                spec,
                change.image or spec.image,
                "image" in fields,
                lambda fresh: container_settings.apply(fresh, change),
            )
        elif change.restart_policy:
            await job.log("Changing the restart policy")
            await asyncio.to_thread(
                engine.request,
                "POST",
                f"/containers/{spec.id}/update",
                {"RestartPolicy": container_settings.restart_policy(change.restart_policy)},
            )
        if change.name:
            await job.log(f"Renaming to {change.name}")
            try:
                await asyncio.to_thread(
                    engine.request, "POST", f"/containers/{target}/rename?name={change.name}"
                )
            except EngineError as exc:
                done = " The other changes were applied." if fields - {"name"} else ""
                raise RuntimeError(f"Couldn't rename it: {exc}.{done}") from exc

    # Field names only: values can be secrets.
    return _start_job(
        request, spec, "Change", "settings", apply, user, db, ", ".join(sorted(fields))
    )


@router.post(
    "/{ref}/recreate", operation_id="recreateContainer", status_code=status.HTTP_202_ACCEPTED
)
async def recreate_container_route(
    ref: ContainerRef,
    body: RecreateIn,
    request: Request,
    runtime: RuntimeDep,
    user: Authed,
    db: DbSession,
) -> JobOut:
    """Recreate with the same settings, optionally on another image. Follow the job."""
    _require_admin(user)
    return await _recreate_job(request, runtime, ref, body.image, "recreate", user, db)


@router.post("/{ref}/update", operation_id="updateContainer", status_code=status.HTTP_202_ACCEPTED)
async def update_container_route(
    ref: ContainerRef, request: Request, runtime: RuntimeDep, user: Authed, db: DbSession
) -> JobOut:
    """Pull the container's image again and recreate it. Follow the job."""
    _require_admin(user)
    return await _recreate_job(request, runtime, ref, None, "update", user, db)


# Last on purpose: any GET registered after this one as /containers/<word> is read as a ref.
@router.get("/{ref}", operation_id="getContainer")
async def get_container(ref: ContainerRef, runtime: RuntimeDep) -> ContainerOut:
    return await _call(service.get_container, runtime, ref)


# ---------------------------------------------------------------- runtime


runtime_router = APIRouter(prefix="/containers/runtime", tags=["containers"])


DOCKER_ACCESS = (
    "Athena's service may not be in the docker group yet: "
    "run `sudo athena service install` to restart it with access"
)


ROOTFUL_PODMAN = (
    "Athena runs as a normal user and couldn't reach a root Podman service. "
    "Install Docker Engine instead, or set up Podman yourself."
)


def _with_sudo(argv: list[str], elevation: Elevation) -> tuple[list[str], str]:
    """`argv` run through sudo, and what to write to its stdin."""
    return ["sudo", "-S", "-k", "-p", "", *argv], elevation.password + "\n"


class RuntimeStartIn(BaseModel):
    password: str | None = Field(default=None, max_length=1024, repr=False)
    """The computer's password, when the capability says `elevation: "password"`."""


@runtime_router.post(
    "/start", operation_id="startContainerRuntime", status_code=status.HTTP_202_ACCEPTED
)
async def start_runtime(
    request: Request, user: Authed, db: DbSession, body: RuntimeStartIn | None = None
) -> JobOut:
    """Start a stopped runtime (e.g. `colima start`). Follow progress at /api/jobs/{id}/events."""
    store: CapabilityStore = request.app.state.capabilities
    manifest = await store.get()
    capability = manifest.get("containers")
    argv = start_command(capability, manifest.os)
    if argv is None or capability is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Athena can't start this runtime. "
            + (capability.detail if capability and capability.detail else ""),
        )
    jobs: JobManager = request.app.state.jobs
    command, stdin = list(argv), None
    if capability.elevation == "password":
        elevation = await host_password(
            request, db, user.user.username, body.password if body else None
        )
        command, stdin = _with_sudo(command, elevation)

    async def run(job: Job) -> None:
        await run_or_fail(job, command, f"Starting {capability.provider}", stdin=stdin)
        await job.log("Re-detecting capabilities…")
        refreshed = await store.refresh()
        containers = refreshed.get("containers")
        if containers is None or not containers.available:
            raise RuntimeError(
                "The runtime started, but Athena still can't reach it: "
                + (containers.detail if containers and containers.detail else "unknown")
                + (f". {DOCKER_ACCESS}" if stdin is not None else "")
            )
        await job.log(containers.detail or "Container runtime is ready")

    job = jobs.start(f"Start {capability.provider}", run, user_visible=True, user_id=user.user.id)
    audit.record(db, user.user.username, "runtime.start", capability.provider)
    return job.out()


class RuntimeInstallIn(BaseModel):
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
    """One of `GET /containers/runtime/options`."""
    password: str | None = Field(default=None, max_length=1024, repr=False)
    """The computer's password (sudo), when the option says `needs_password`."""


async def _install_context(request: Request) -> tuple[str, str, set[str], str | None, set[str]]:
    """The host for `plan_install`; the last set is the managers that need the password."""
    manifest = await request.app.state.capabilities.get()
    managers: set[str] = set()
    with_password: set[str] = set()
    for c in manifest.capabilities:
        if not c.id.startswith("packages."):
            continue
        name = c.id.removeprefix("packages.")
        if c.available:
            managers.add(name)
        elif manifest.os == "linux" and c.elevation == "password":
            managers.add(name)
            with_password.add(name)
    containers = manifest.get("containers")
    provider = containers.provider if containers and containers.available else None
    return manifest.os, manifest.arch, managers, provider, with_password


@runtime_router.get("/options", operation_id="listContainerRuntimeOptions")
async def runtime_options(request: Request, user: Authed) -> list[RuntimeOption]:
    """The runtimes that make sense on this host, and whether Athena can install each."""
    _require_admin(user)
    os_name, arch, managers, provider, with_password = await _install_context(request)
    options = options_for(os_name, arch, managers, provider)  # pyright: ignore[reportArgumentType]
    for option in options:
        if option.can_install and with_password:
            plan = plan_install(option.id, os_name, arch, managers)  # pyright: ignore[reportArgumentType]
            option.needs_password = plan is not None and plan.needs_root
            if option.needs_password and option.id == "podman":
                option.can_install, option.needs_password = False, False
                option.manual = [ROOTFUL_PODMAN]
    return options


@runtime_router.post(
    "/install", operation_id="installContainerRuntime", status_code=status.HTTP_202_ACCEPTED
)
async def install_runtime(
    body: RuntimeInstallIn, request: Request, user: Authed, db: DbSession
) -> JobOut:
    """Install a runtime from `/options`. Follow progress at /api/jobs/{id}/events."""
    _require_admin(user)
    os_name, arch, managers, _, with_password = await _install_context(request)
    plan = plan_install(body.id, os_name, arch, managers)  # pyright: ignore[reportArgumentType]
    if plan is not None and plan.needs_root and with_password and body.id == "podman":
        raise HTTPException(status.HTTP_409_CONFLICT, ROOTFUL_PODMAN)
    if plan is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Athena can't install {body.id} on this host"
        )
    jobs: JobManager = request.app.state.jobs
    store: CapabilityStore = request.app.state.capabilities
    elevation = None
    if plan.needs_root and with_password:
        elevation = await host_password(request, db, user.user.username, body.password)

    async def body_fn(job: Job) -> None:
        async def step(argv: list[str]) -> None:
            command, stdin = resolve(argv), None
            if elevation is not None:
                command, stdin = _with_sudo(command, elevation)
            await run_or_fail(job, command, f"{argv[0]}", env=command_env(), stdin=stdin)

        await run_plan(plan, step, job.log)
        await job.log("Re-detecting capabilities…")
        refreshed = await store.refresh()
        containers = refreshed.get("containers")
        if containers is not None and containers.available:
            await job.log(containers.detail or "Container runtime is ready")
        else:
            await job.log(
                (plan.note + " " if plan.note else "")
                + "Installed. Start it from the runtime step, then check again."
                + (f" {DOCKER_ACCESS}." if elevation is not None else "")
            )

    job = jobs.start(f"Install {body.id}", body_fn)
    audit.record(db, user.user.username, "containers.runtime_install", body.id)
    return job.out()
