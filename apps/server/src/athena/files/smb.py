"""SMB shares: publish a file location over the network via the host's Samba server.

Linux (the service runs as a normal user, so this goes through sudo with the
admin's password; a root Athena does it directly): Athena adds a share section to
/etc/samba/smb.conf and reloads smbd, so the folder is available as
\\\\server\\share on the LAN. macOS and Windows have SMB sharing built in, but
creating a share from Athena is wired on macOS (`sharing`, Athena as root) and Windows
(`New-SmbShare`, elevated).
The API checks the `shares.smb` capability before calling in here and passes its provider.

See docs/design/files.md ("SMB/NFS where the OS supports it").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlmodel import Session, select

from athena.db.models import FileLocation, SmbShare
from athena.files import netshare
from athena.files.locations import get as get_location
from athena.files.paths import BadPath, Conflict, NotFound

SMB_CONF = Path("/etc/samba/smb.conf")
SHARE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")


RESERVED_NAMES = {"global", "homes", "printers", "print$"}
"""Samba's own sections: a share with one of these names would change the server itself."""


class ShareNameTaken(Conflict):
    """An SMB share with that name already exists."""


@dataclass
class SmbShareEntry:
    id: int
    name: str
    location_id: int
    location_name: str
    path: str
    folder: str
    read_only: bool
    guest_ok: bool
    created_at: datetime


# ------------------------------------------------------------------ entries


def _entry(db: Session, share: SmbShare) -> SmbShareEntry:
    loc = db.get(FileLocation, share.location_id)
    return SmbShareEntry(
        id=share.id,
        name=share.name,
        location_id=share.location_id,
        location_name=loc.name if loc else "(removed)",
        path=share.path,
        folder=netshare.subfolder_of(loc.path, share.path) if loc else "",
        read_only=share.read_only,
        guest_ok=share.guest_ok,
        created_at=share.created_at,
    )


def list_shares(db: Session) -> list[SmbShareEntry]:
    """The SMB shares Athena created, newest first."""
    rows = db.exec(select(SmbShare).order_by(SmbShare.id.desc())).all()  # type: ignore[union-attr]
    return [_entry(db, share) for share in rows]


# ------------------------------------------------------------------ Samba config


def _reload_smbd() -> None:
    netshare.run_reload(["systemctl", "reload", "smbd"], "Samba")


def _with_share_section(
    text: str | None, name: str, share_path: str, read_only: bool, guest_ok: bool
) -> str:
    section = (
        "\n"
        f"[{name}]\n"
        f"   path = {share_path}\n"
        f"   read only = {'yes' if read_only else 'no'}\n"
        f"   guest ok = {'yes' if guest_ok else 'no'}\n"
        f"   comment = Athena share\n"
    )
    # smbd needs at least a [global] section; add a minimal one so a brand-new
    # smb.conf is valid.
    return ("[global]\n" if text is None else text) + section


def _check_samba(text: str, name: str, share_path: str) -> None:
    """Refuse what would change more of smb.conf than the share's own new section."""
    if name.lower() in RESERVED_NAMES:
        raise BadPath(f"{name} is reserved by Samba: choose another name")
    sections = re.findall(r"^\s*\[([^\]\n]*)\]", text, re.MULTILINE)
    if name.lower() in (section.strip().lower() for section in sections):
        raise ShareNameTaken(f"smb.conf already has a share named {name}")
    # A trailing backslash continues the line onto the next setting.
    if share_path.endswith("\\"):
        raise BadPath("A folder name ending in a backslash can't be shared")


def _without_share_section(text: str, name: str) -> str:
    marker = re.compile(r"\[" + re.escape(name) + r"\]")
    out: list[str] = []
    skip = False
    for line in text.splitlines(keepends=True):
        if skip:
            if line.startswith("[") and line.endswith("]\n"):
                skip = False
                out.append(line)
            continue
        if marker.match(line.strip()):
            skip = True
            continue
        out.append(line)
    return "".join(out)


POWERSHELL = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]


def _windows_add(name: str, path: str, read_only: bool) -> None:
    """Windows: `New-SmbShare`. Name and path travel in the environment, never in the
    script text. Share permissions give Everyone the access; the folder's own NTFS
    permissions still decide who can really read or write."""
    access = "-ReadAccess" if read_only else "-FullAccess"
    script = (
        "$ErrorActionPreference = 'Stop'; "
        "New-SmbShare -Name $env:ATHENA_SHARE_NAME -Path $env:ATHENA_SHARE_PATH "
        f"{access} Everyone | Out-Null"
    )
    env = {"ATHENA_SHARE_NAME": name, "ATHENA_SHARE_PATH": path}
    netshare.run_command([*POWERSHELL, script], f"share {name}", env)


def _windows_remove(name: str) -> None:
    script = "$ErrorActionPreference = 'Stop'; Remove-SmbShare -Name $env:ATHENA_SHARE_NAME -Force"
    netshare.run_command(
        [*POWERSHELL, script], f"remove the {name} share", {"ATHENA_SHARE_NAME": name}
    )


def _macos_add(name: str, path: str, read_only: bool, guest_ok: bool) -> None:
    """macOS: `sharing -a` publishes a share point over SMB. The record name equals the
    share name, so `sharing -r <name>` removes it again."""
    argv = [
        "sharing",
        "-a",
        path,
        "-n",
        name,
        "-S",
        name,
        "-s",
        "001",
        "-g",
        "001" if guest_ok else "000",
        "-R",
        "1" if read_only else "0",
    ]
    netshare.run_command(argv, f"share {name}")


# ------------------------------------------------------------------ public API


def create_share(
    db: Session,
    location_id: int,
    name: str,
    *,
    read_only: bool = False,
    guest_ok: bool = False,
    provider: str = "samba",
    conf: Path = SMB_CONF,
    folder: str = "",
) -> SmbShareEntry:
    """Create an SMB share for `location_id` (or a `folder` inside it) and publish it through Samba.

    The caller has checked the `shares.smb` capability. If Samba refuses the new
    configuration it is rolled back and `ShareReloadFailed` is raised.
    """
    loc = get_location(db, location_id)
    shared = netshare.shared_folder(loc.path, folder)
    if not SHARE_NAME.fullmatch(name):
        raise BadPath(
            "Use letters, digits, _, - and . (up to 63 chars), not starting with - or a space"
        )
    taken = db.exec(select(SmbShare).where(SmbShare.name == name)).first()
    if taken is not None:
        raise ShareNameTaken(f"An SMB share named {name} already exists")

    if provider == "smbshare":
        if guest_ok:
            raise BadPath(
                "Windows can't share a folder to guests from here: turn off guest access "
                "and sign in with a Windows account"
            )
        _windows_add(name, shared, read_only)
    elif provider == "sharing":
        _macos_add(name, shared, read_only, guest_ok)
    else:
        old = conf.read_text(encoding="utf-8") if conf.exists() else None
        _check_samba(old or "", name, shared)
        new = _with_share_section(old, name, shared, read_only, guest_ok)
        netshare.swap_config(conf, new, _reload_smbd)

    share = SmbShare(
        name=name,
        location_id=location_id,
        path=shared,
        read_only=read_only,
        guest_ok=guest_ok,
    )
    db.add(share)
    db.commit()
    db.refresh(share)
    return _entry(db, share)


def remove_share(
    db: Session,
    share_id: int,
    *,
    provider: str = "samba",
    conf: Path = SMB_CONF,
) -> None:
    """Remove an SMB share: drop its smb.conf section and the tracking row."""
    share = db.get(SmbShare, share_id)
    if share is None:
        raise NotFound("No such SMB share")

    if provider == "smbshare":
        _windows_remove(share.name)
    elif provider == "sharing":
        netshare.run_command(["sharing", "-r", share.name], f"remove the {share.name} share")
    elif conf.exists():
        new = _without_share_section(conf.read_text(encoding="utf-8"), share.name)
        netshare.swap_config(conf, new, _reload_smbd)

    db.delete(share)
    db.commit()
