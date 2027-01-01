"""SMB shares (docs/design/files.md): publish a file location over the network
via the host's Samba server.

`router` (/api/shares/smb) is for the signed-in admin: list, create and remove SMB
shares. Only Linux is wired (Athena edits /etc/samba/smb.conf and reloads smbd);
macOS and Windows report the capability as unsupported until their share creation
is wired.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from athena import audit
from athena.api.files import _fail, _run
from athena.api.netshares import (
    HostPassword,
    password_attempts,
    release_mount,
    require_share_capability,
    share_elevation,
)
from athena.auth.deps import Authed, DbSession
from athena.db.models import SmbShare
from athena.files import smb
from athena.files.netshare import with_elevation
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
    created_at: datetime


class SmbShareIn(BaseModel):
    location: int
    folder: str = ""
    """A folder inside the location to share, relative to it; empty shares the whole location."""
    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")]
    """The share name as it appears on the network."""
    read_only: bool = False
    guest_ok: bool = False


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
    elevation = share_elevation(cap, password)
    with password_attempts(request, db, user.user.username, elevation):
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
    elevation = share_elevation(cap, password)
    with password_attempts(request, db, user.user.username, elevation):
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
