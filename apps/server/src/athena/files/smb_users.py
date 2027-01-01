"""Samba users (Linux): Athena sets their Samba password, and creates a Linux account with
no login for a name that doesn't exist yet. Passwords go to `smbpasswd` on stdin and are
never stored by Athena."""

from __future__ import annotations

import re
from pathlib import Path

from sqlmodel import Session, select

from athena.db.models import SmbShare, SmbUser
from athena.files import netshare, smb
from athena.files.paths import BadPath, Conflict, NotFound

USERNAME = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
MIN_PASSWORD = 8
FIRST_REGULAR_UID = 1000
NOBODY_UID = 65534
COMMENT = "Athena file share"


def _uid(username: str) -> int | None:
    import pwd

    try:
        return pwd.getpwnam(username).pw_uid
    except KeyError:
        return None


def _made_by_athena(username: str) -> bool:
    """Still the account Athena created, not one someone made later under the same name."""
    import pwd

    try:
        return pwd.getpwnam(username).pw_gecos.split(",")[0] == COMMENT
    except KeyError:
        return False


def _has_samba_entry(username: str) -> bool:
    try:
        netshare.run_command(["pdbedit", "-u", username], f"look up the Samba user {username}")
    except netshare.ShareReloadFailed as exc:
        # Unsure counts as "has one": Athena then never deletes it.
        return "not found" not in exc.message.lower()
    return True


def _nologin() -> str:
    return next(
        (p for p in ("/usr/sbin/nologin", "/sbin/nologin") if Path(p).exists()),
        "/usr/sbin/nologin",
    )


def _check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise BadPath(f"Use a password of at least {MIN_PASSWORD} characters")
    if not password.isprintable():
        raise BadPath("The password can't contain line breaks or control characters")


def _set_password(username: str, password: str) -> None:
    netshare.run_command(
        ["smbpasswd", "-s", "-a", username],
        f"set the Samba password of {username}",
        input_text=f"{password}\n{password}\n",
    )


def _get(db: Session, username: str) -> SmbUser:
    user = db.exec(select(SmbUser).where(SmbUser.username == username)).first()
    if user is None:
        raise NotFound("No such Samba user")
    return user


def list_users(db: Session) -> list[SmbUser]:
    return list(db.exec(select(SmbUser).order_by(SmbUser.username)).all())


def add_user(db: Session, username: str, password: str) -> SmbUser:
    if not USERNAME.fullmatch(username):
        raise BadPath(
            "Use lowercase letters, digits, _ and - (up to 32 chars), starting with a letter or _"
        )
    _check_password(password)
    if db.exec(select(SmbUser).where(SmbUser.username == username)).first() is not None:
        raise Conflict(f"The Samba user {username} already exists")
    uid = _uid(username)
    if uid is not None and not FIRST_REGULAR_UID <= uid < NOBODY_UID:
        raise BadPath(f"{username} is a system account: pick another name")
    created = uid is None
    if created:
        netshare.run_command(
            [
                "useradd",
                "--no-create-home",
                "--shell",
                _nologin(),
                "--comment",
                COMMENT,
                username,
            ],
            f"create the account {username}",
        )
    try:
        had_entry = not created and _has_samba_entry(username)
        _set_password(username, password)
    except BaseException:
        if created:
            netshare.run_command(["userdel", username], f"remove the account {username}")
        raise
    user = SmbUser(username=username, created_account=created, created_entry=not had_entry)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def set_password(db: Session, username: str, password: str) -> None:
    _get(db, username)
    _check_password(password)
    _set_password(username, password)


def remove_user(db: Session, username: str, *, conf: Path = smb.SMB_CONF) -> None:
    user = _get(db, username)
    affected = [s for s in db.exec(select(SmbShare)).all() if username in smb.split_users(s.users)]
    # A share left with no users would open to every Samba user.
    if alone := [s.name for s in affected if smb.split_users(s.users) == [username]]:
        raise Conflict(
            f"{username} is the only user of {', '.join(alone)}: change or remove that share first"
        )
    for share in affected:
        share.users = ",".join(u for u in smb.split_users(share.users) if u != username)
    smb.rewrite_sections(affected, conf)
    for share in affected:
        db.add(share)
    db.commit()
    if user.created_entry:
        try:
            netshare.run_command(["smbpasswd", "-x", username], f"remove the Samba user {username}")
        except netshare.ShareReloadFailed as exc:
            if "failed to find" not in exc.message.lower():
                raise
    if user.created_account and _made_by_athena(username):
        netshare.run_command(["userdel", username], f"remove the account {username}")
    db.delete(user)
    db.commit()
