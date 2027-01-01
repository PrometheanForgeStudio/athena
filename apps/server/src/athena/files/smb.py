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

from athena.db.models import FileLocation, SmbShare, SmbUser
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
    users: list[str]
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
        users=split_users(share.users),
        created_at=share.created_at,
    )


def split_users(users: str) -> list[str]:
    return [u for u in users.split(",") if u]


def list_shares(db: Session) -> list[SmbShareEntry]:
    """The SMB shares Athena created, newest first."""
    rows = db.exec(select(SmbShare).order_by(SmbShare.id.desc())).all()  # type: ignore[union-attr]
    return [_entry(db, share) for share in rows]


# ------------------------------------------------------------------ Samba config


def _reload_smbd() -> None:
    netshare.run_reload(["systemctl", "reload", "smbd"], "Samba")


def _owner(path: str) -> str | None:
    """The folder's owner, if it's a person's account: never root's or a service's rights."""
    try:
        import pwd

        uid = Path(path).stat().st_uid
        return pwd.getpwuid(uid).pw_name if 1000 <= uid < 65534 else None
    except (ImportError, KeyError, OSError):
        return None


def _home(username: str) -> Path:
    import pwd

    return Path(pwd.getpwnam(username).pw_dir).resolve()


def _check_owner_access(share_path: str) -> None:
    """Chosen users act as the folder's owner, so the folder mustn't hold the owner's keys:
    writing to a home folder (`~/.ssh`) would be a sign-in as that person."""
    if (owner := _owner(share_path)) is None:
        return
    folder, home = Path(share_path).resolve(), _home(owner)
    hidden = folder.is_relative_to(home) and any(
        part.startswith(".") for part in folder.relative_to(home).parts
    )
    if home.is_relative_to(folder) or hidden:
        raise BadPath(
            f"Choosing users would give them {owner}'s sign-in files here. Share a folder "
            "inside the home folder, or don't choose users"
        )


def _with_share_section(
    text: str | None,
    name: str,
    share_path: str,
    read_only: bool,
    guest_ok: bool,
    users: list[str],
) -> str:
    section = (
        "\n"
        f"[{name}]\n"
        f"   path = {share_path}\n"
        f"   read only = {'yes' if read_only else 'no'}\n"
        f"   guest ok = {'yes' if guest_ok else 'no'}\n"
        f"   comment = Athena share\n"
    )
    if users and not guest_ok:
        section += f"   valid users = {' '.join(users)}\n"
        # The chosen users rarely own the folder, so their file access runs as its owner.
        if owner := _owner(share_path):
            section += f"   force user = {owner}\n"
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


_SECTION_HEADER = re.compile(r"^\s*\[[^\]\n]*\]")
_ATHENA_KEYS = {"path", "read only", "guest ok", "comment", "valid users", "force user"}


def _split_section(text: str, name: str) -> tuple[str, list[str], str] | None:
    """(text before the `name` section, the lines in it Athena didn't write, text after)."""
    lines = text.splitlines(keepends=True)
    marker = re.compile(r"\[" + re.escape(name) + r"\]")
    start = next((i for i, line in enumerate(lines) if marker.match(line.strip())), None)
    if start is None:
        return None
    end = next(
        (i for i in range(start + 1, len(lines)) if _SECTION_HEADER.match(lines[i])), len(lines)
    )
    extra = [
        line if line.endswith("\n") else line + "\n"
        for line in lines[start + 1 : end]
        if line.strip() and line.partition("=")[0].strip().lower() not in _ATHENA_KEYS
    ]
    return "".join(lines[:start]), extra, "".join(lines[end:])


def _without_share_section(text: str, name: str) -> str:
    if (parts := _split_section(text, name)) is None:
        return text
    before, extra, after = parts
    # An `include` or a comment below the section isn't part of the share.
    kept = [x for x in extra if x.lstrip().startswith(("#", ";", "include"))]
    return before + "".join(kept) + after


def _replace_section(text: str, old_name: str, share: SmbShare) -> str:
    """`text` with the section rewritten where it was, keeping settings added by hand."""
    before, extra, after = _split_section(text, old_name) or (text, [], "")
    head = before.rstrip("\n")
    section = _with_share_section(
        head + "\n" if head else None,
        share.name,
        share.path,
        share.read_only,
        share.guest_ok,
        split_users(share.users),
    )
    return section + "".join(extra) + ("\n" + after if after else "")


def rewrite_sections(shares: list[SmbShare], conf: Path) -> None:
    """Rewrite these shares' sections in one change, and reload Samba. A section someone
    removed by hand stays removed."""
    if not shares or not conf.exists():
        return
    old = text = conf.read_text(encoding="utf-8")
    for share in shares:
        if _split_section(text, share.name):
            text = _replace_section(text, share.name, share)
    if text != old:
        netshare.swap_config(conf, text, _reload_smbd)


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
    try:
        netshare.run_command(
            [*POWERSHELL, script], f"remove the {name} share", {"ATHENA_SHARE_NAME": name}
        )
    except netshare.ShareReloadFailed as exc:
        # Already gone (an edit that failed half way): nothing left to remove.
        if "No MSFT_SMBShare objects found" not in exc.message:
            raise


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


def _check(
    db: Session,
    name: str,
    *,
    guest_ok: bool,
    users: list[str],
    provider: str,
    share_id: int | None = None,
) -> list[str]:
    """Refuse settings this host can't publish; returns the users without repeats."""
    if not SHARE_NAME.fullmatch(name):
        raise BadPath(
            "Use letters, digits, _, - and . (up to 63 chars), not starting with - or a space"
        )
    taken = db.exec(select(SmbShare).where(SmbShare.name == name)).first()
    if taken is not None and taken.id != share_id:
        raise ShareNameTaken(f"An SMB share named {name} already exists")
    if provider == "smbshare" and guest_ok:
        raise BadPath(
            "Windows can't share a folder to guests from here: turn off guest access "
            "and sign in with a Windows account"
        )
    users = [] if guest_ok else list(dict.fromkeys(users))
    if users and provider != "samba":
        raise BadPath("Choosing users is only possible with Samba on Linux")
    known = set(db.exec(select(SmbUser.username)).all())
    if unknown := [u for u in users if u not in known]:
        raise BadPath(f"No such Samba user: {', '.join(unknown)}")
    return users


def _publish(share: SmbShare, provider: str, conf: Path) -> None:
    if provider == "smbshare":
        _windows_add(share.name, share.path, share.read_only)
    elif provider == "sharing":
        _macos_add(share.name, share.path, share.read_only, share.guest_ok)
    else:
        old = conf.read_text(encoding="utf-8") if conf.exists() else None
        new = _with_share_section(
            old,
            share.name,
            share.path,
            share.read_only,
            share.guest_ok,
            split_users(share.users),
        )
        netshare.swap_config(conf, new, _reload_smbd)


def _unpublish(name: str, provider: str, conf: Path) -> None:
    if provider == "smbshare":
        _windows_remove(name)
    elif provider == "sharing":
        netshare.run_command(["sharing", "-r", name], f"remove the {name} share")
    elif conf.exists():
        new = _without_share_section(conf.read_text(encoding="utf-8"), name)
        netshare.swap_config(conf, new, _reload_smbd)


def create_share(
    db: Session,
    location_id: int,
    name: str,
    *,
    read_only: bool = False,
    guest_ok: bool = False,
    users: list[str] | None = None,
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
    users = _check(db, name, guest_ok=guest_ok, users=users or [], provider=provider)
    if provider == "samba":
        _check_samba(conf.read_text(encoding="utf-8") if conf.exists() else "", name, shared)
        if users:
            _check_owner_access(shared)
    share = SmbShare(
        name=name,
        location_id=location_id,
        path=shared,
        read_only=read_only,
        guest_ok=guest_ok,
        users=",".join(users),
    )
    _publish(share, provider, conf)
    db.add(share)
    db.commit()
    db.refresh(share)
    return _entry(db, share)


def update_share(
    db: Session,
    share_id: int,
    name: str,
    *,
    read_only: bool,
    guest_ok: bool,
    users: list[str] | None = None,
    provider: str = "samba",
    conf: Path = SMB_CONF,
) -> SmbShareEntry:
    """Change a share's name, access and users. The shared folder stays the same."""
    share = db.get(SmbShare, share_id)
    if share is None:
        raise NotFound("No such SMB share")
    users = _check(
        db,
        name,
        guest_ok=guest_ok,
        users=users or [],
        provider=provider,
        share_id=share_id,
    )
    new = SmbShare(
        name=name,
        location_id=share.location_id,
        path=share.path,
        read_only=read_only,
        guest_ok=guest_ok,
        users=",".join(users),
    )
    if provider == "samba":
        text = conf.read_text(encoding="utf-8") if conf.exists() else ""
        _check_samba(_without_share_section(text, share.name), name, share.path)
        if users:
            _check_owner_access(share.path)
        netshare.swap_config(conf, _replace_section(text, share.name, new), _reload_smbd)
    elif (name, read_only, guest_ok) != (share.name, share.read_only, share.guest_ok):
        # `sharing` and New-SmbShare can't change everything in place: publish it again.
        _unpublish(share.name, provider, conf)
        try:
            _publish(new, provider, conf)
        except BaseException:
            _publish(share, provider, conf)
            raise
    share.name = new.name
    share.read_only = new.read_only
    share.guest_ok = new.guest_ok
    share.users = new.users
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
    _unpublish(share.name, provider, conf)
    db.delete(share)
    db.commit()
