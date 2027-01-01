"""SMB shares (docs/design/files.md): publish a file location over the network
via the host's Samba server.

`router` (/api/shares/smb) is for the signed-in admin: list, create, edit and remove
SMB shares, and on Linux manage the Samba users who may open them. Linux edits
/etc/samba/smb.conf and reloads smbd; macOS uses `sharing` and Windows `New-SmbShare`.
"""

import asyncio
import subprocess
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from athena import audit
from athena.api.files import _fail, _run
from athena.api.netshares import (
    HostPassword,
    release_mount,
    require_share_capability,
    share_elevation,
)
from athena.auth.deps import Authed, DbSession
from athena.db.models import SmbShare
from athena.files import smb, smb_users
from athena.files.netshare import Elevation, with_elevation
from athena.files.paths import FileError

router = APIRouter(prefix="/shares/smb", tags=["smb shares"])


class SmbShareOut(BaseModel):
    id: int
    name: str
    """The share name as it appears on the network (\\\\server\\name)."""
    location_id: int
    location_name: str
    path: str
    """The shared folder's absolute path on the host."""
    folder: str
    """Where it sits inside the location, `/`-separated; empty for the whole location."""
    read_only: bool
    guest_ok: bool
    users: list[str]
    """Samba users who may connect; empty means any Samba user (or anyone, for guests)."""
    created_at: datetime


class SmbShareIn(BaseModel):
    location: int
    folder: str = ""
    """A folder inside the location to share, relative to it; empty shares the whole location."""
    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")]
    """The share name as it appears on the network."""
    read_only: bool = False
    guest_ok: bool = False
    users: Annotated[list[str], Field(max_length=30)] = []
    """Samba users who may connect (Linux); ignored for guest shares."""


class SmbShareEdit(BaseModel):
    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")]
    read_only: bool = False
    guest_ok: bool = False
    users: Annotated[list[str], Field(max_length=30)] = []


class SmbHostOut(BaseModel):
    manages_users: bool
    """Athena can create Samba users on this host (Linux)."""
    file_sharing_off: bool
    """macOS's File Sharing is switched off, so no share can be reached."""


class SmbUserOut(BaseModel):
    username: str
    created_account: bool
    """Athena created the computer account; removing the user deletes it."""


class SmbPasswordIn(BaseModel):
    password: str = Field(min_length=smb_users.MIN_PASSWORD, max_length=127, repr=False)


class SmbUserIn(SmbPasswordIn):
    username: str = Field(pattern=smb_users.USERNAME.pattern)


def _out(entry: smb.SmbShareEntry) -> SmbShareOut:
    return SmbShareOut(
        id=entry.id,
        name=entry.name,
        location_id=entry.location_id,
        location_name=entry.location_name,
        path=entry.path,
        folder=entry.folder,
        read_only=entry.read_only,
        guest_ok=entry.guest_ok,
        users=entry.users,
        created_at=entry.created_at,
    )


@router.get("", operation_id="listSmbShares")
def list_smb_shares(db: DbSession) -> list[SmbShareOut]:
    """The SMB shares Athena created, newest first."""
    return [_out(entry) for entry in smb.list_shares(db)]


@router.post("", operation_id="createSmbShare", status_code=status.HTTP_201_CREATED)
async def create_smb_share(
    body: SmbShareIn,
    request: Request,
    user: Authed,
    db: DbSession,
    password: HostPassword = None,
) -> SmbShareOut:
    """Share a location over SMB. On Linux this writes a section to
    /etc/samba/smb.conf and reloads smbd (with the host password unless Athena is root)."""
    cap = await require_share_capability(request, "shares.smb")
    elevation = await share_elevation(request, db, user.user.username, cap, password)
    try:
        entry = await _run(
            with_elevation(
                elevation,
                lambda: smb.create_share(
                    db,
                    body.location,
                    body.name,
                    read_only=body.read_only,
                    guest_ok=body.guest_ok,
                    users=body.users,
                    provider=cap.provider or "samba",
                    folder=body.folder,
                ),
            )
        )
    except FileError as exc:
        raise _fail(exc) from exc
    audit.record(
        db,
        user.user.username,
        "smb.share.create",
        f"SMB:{body.name}",
        f"{entry.location_name} ({entry.path})",
    )
    return _out(entry)


@router.delete("/{share_id}", operation_id="removeSmbShare", status_code=status.HTTP_204_NO_CONTENT)
async def remove_smb_share(
    share_id: int,
    request: Request,
    user: Authed,
    db: DbSession,
    password: HostPassword = None,
) -> None:
    """Remove an SMB share: drop its smb.conf section and the tracking row."""
    share = db.get(SmbShare, share_id)
    if share is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such SMB share")
    location_id = share.location_id
    cap = await require_share_capability(request, "shares.smb")
    elevation = await share_elevation(request, db, user.user.username, cap, password)
    try:
        await _run(
            with_elevation(
                elevation,
                lambda: smb.remove_share(db, share_id, provider=cap.provider or "samba"),
            )
        )
    except FileError as exc:
        raise _fail(exc) from exc
    await release_mount(request, db, location_id)
    audit.record(db, user.user.username, "smb.share.remove", f"SMB:{share.name}")


@router.put("/{share_id}", operation_id="updateSmbShare")
async def update_smb_share(
    share_id: int,
    body: SmbShareEdit,
    request: Request,
    user: Authed,
    db: DbSession,
    password: HostPassword = None,
) -> SmbShareOut:
    """Change a share's name, access and users without removing it."""
    if db.get(SmbShare, share_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such SMB share")
    cap = await require_share_capability(request, "shares.smb")
    elevation = await share_elevation(request, db, user.user.username, cap, password)
    try:
        entry = await _run(
            with_elevation(
                elevation,
                lambda: smb.update_share(
                    db,
                    share_id,
                    body.name,
                    read_only=body.read_only,
                    guest_ok=body.guest_ok,
                    users=body.users,
                    provider=cap.provider or "samba",
                ),
            )
        )
    except FileError as exc:
        raise _fail(exc) from exc
    audit.record(
        db,
        user.user.username,
        "smb.share.update",
        f"SMB:{entry.name}",
        f"{entry.location_name} ({entry.path})",
    )
    return _out(entry)


def _file_sharing_off() -> bool:
    try:
        result = subprocess.run(
            ["launchctl", "print", "system/com.apple.smbd"],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode != 0


@router.get("/host", operation_id="getSmbHost")
async def get_smb_host(request: Request) -> SmbHostOut:
    """What the SMB page needs to know about this computer."""
    cap = await require_share_capability(request, "shares.smb")
    return SmbHostOut(
        manages_users=cap.provider == "samba",
        file_sharing_off=cap.provider == "sharing" and await asyncio.to_thread(_file_sharing_off),
    )


async def _users_elevation(
    request: Request, db: DbSession, username: str, password: str | None
) -> Elevation | None:
    cap = await require_share_capability(request, "shares.smb")
    if cap.provider != "samba":
        raise HTTPException(
            status.HTTP_501_NOT_IMPLEMENTED, "Samba users can only be managed on Linux"
        )
    return await share_elevation(request, db, username, cap, password)


@router.get("/users", operation_id="listSmbUsers")
def list_smb_users(db: DbSession) -> list[SmbUserOut]:
    return [
        SmbUserOut(username=u.username, created_account=u.created_account)
        for u in smb_users.list_users(db)
    ]


@router.post("/users", operation_id="createSmbUser", status_code=status.HTTP_201_CREATED)
async def create_smb_user(
    body: SmbUserIn,
    request: Request,
    user: Authed,
    db: DbSession,
    password: HostPassword = None,
) -> SmbUserOut:
    """Add a Samba user, creating a computer account with no login if the name is new."""
    elevation = await _users_elevation(request, db, user.user.username, password)
    try:
        added = await _run(
            with_elevation(elevation, lambda: smb_users.add_user(db, body.username, body.password))
        )
    except FileError as exc:
        raise _fail(exc) from exc
    audit.record(db, user.user.username, "smb.user.create", body.username)
    return SmbUserOut(username=added.username, created_account=added.created_account)


@router.put(
    "/users/{username}",
    operation_id="setSmbUserPassword",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def set_smb_user_password(
    username: str,
    body: SmbPasswordIn,
    request: Request,
    user: Authed,
    db: DbSession,
    password: HostPassword = None,
) -> None:
    elevation = await _users_elevation(request, db, user.user.username, password)
    try:
        await _run(
            with_elevation(elevation, lambda: smb_users.set_password(db, username, body.password))
        )
    except FileError as exc:
        raise _fail(exc) from exc
    audit.record(db, user.user.username, "smb.user.password", username)


@router.delete(
    "/users/{username}", operation_id="removeSmbUser", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_smb_user(
    username: str,
    request: Request,
    user: Authed,
    db: DbSession,
    password: HostPassword = None,
) -> None:
    elevation = await _users_elevation(request, db, user.user.username, password)
    try:
        await _run(with_elevation(elevation, lambda: smb_users.remove_user(db, username)))
    except FileError as exc:
        raise _fail(exc) from exc
    audit.record(db, user.user.username, "smb.user.remove", username)
