"""The OS account Athena runs as, and the permissions of its folders.

The installer records the user who ran it in `/etc/athena/host-user.json`. The
service normally runs as that user already (the systemd unit has User=/Group=), so
`resolve_host_user` returns the current user. When Athena is started as root anyway
(a manual `sudo athena serve`, an old service, a container), the record lets Athena
drop the terminal and chown data to that user instead of guessing UID 1000.

The record is written by `athena service install` when it runs as root with a user
(the installer does this). A root process with no valid record has no "installing
user": it must not invent one, and the terminal refuses to open.
"""

import contextlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

HOST_USER_RECORD = Path("/etc/athena/host-user.json")
RECORD_VERSION = 1

# App data and a user's files are shared with every local user. The database,
# secret key, settings, logs and updates stay private (see _private/make_private).
SHARED_DIR_MODE = 0o777
PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600
# The data root is traversable so the shared folders below reach other users, but
# it is not writable by them: the database and private files live in it.
DATA_ROOT_MODE = 0o755


@dataclass(frozen=True)
class HostUser:
    username: str
    uid: int
    gid: int
    group: str
    home: Path
    shell: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": RECORD_VERSION,
            "username": self.username,
            "uid": self.uid,
            "gid": self.gid,
            "group": self.group,
            "home": str(self.home),
            "shell": self.shell,
        }


def _posix() -> bool:
    return os.name == "posix"


def current_user() -> HostUser:
    """The account the process is running as (POSIX) or the Windows user."""
    if not _posix() or not callable(getattr(os, "getuid", None)):
        import getpass

        home = Path(os.environ.get("USERPROFILE") or Path.home())
        return HostUser(
            username=getpass.getuser(),
            uid=-1,
            gid=-1,
            group=getpass.getuser(),
            home=home,
            shell=os.environ.get("SHELL", "powershell.exe"),
        )
    try:
        import grp
        import pwd

        pw = pwd.getpwuid(os.getuid())
        gr = grp.getgrgid(pw.pw_gid)
    except KeyError as exc:  # pragma: no cover - the process must have a user
        raise RuntimeError(f"can't resolve the current user: {exc}") from exc
    shell = pw.pw_shell or "/bin/sh"
    return HostUser(
        username=pw.pw_name,
        uid=pw.pw_uid,
        gid=pw.pw_gid,
        group=gr.gr_name,
        home=Path(pw.pw_dir),
        shell=shell,
    )


def _validate_record(data: dict[str, Any]) -> HostUser | None:
    try:
        username = str(data["username"])
        uid = int(data["uid"])
        gid = int(data["gid"])
        group = str(data["group"])
        home = Path(str(data["home"]))
        shell = str(data["shell"])
    except (KeyError, TypeError, ValueError):
        return None
    try:
        import grp
        import pwd

        pw = pwd.getpwnam(username)
        gr = grp.getgrgid(gid)
    except (KeyError, OSError):
        return None
    # The names and the ids have to agree: a hand-edited record can't make Athena
    # drop into a different account than the one it names.
    if pw.pw_uid != uid or pw.pw_gid != gid or gr.gr_name != group:
        return None
    if pw.pw_name != username:
        return None
    if not home.is_dir():
        return None
    if not shell or not os.path.isfile(shell) or not os.access(shell, os.X_OK):
        return None
    return HostUser(
        username=username,
        uid=uid,
        gid=gid,
        group=group,
        home=home,
        shell=shell,
    )


def read_host_user(path: Path | None = None) -> HostUser | None:
    """The recorded installing user, or None when missing/invalid.

    A missing or broken record is None, not an exception: a root Athena started
    before the record existed should say so in the terminal rather than guess.
    """
    path = path or HOST_USER_RECORD
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return _validate_record(data)


def write_host_user_record(user: HostUser, path: Path | None = None) -> Path:
    """Write the record (root-owned, readable by the root service fallback)."""
    path = path or HOST_USER_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(user.as_dict(), indent=2) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(path, 0o644)
    return path


def _host_user_for_name(username: str) -> HostUser:
    """Resolve a HostUser by login name, validated against the real password DB."""
    import grp
    import pwd

    pw = pwd.getpwnam(username)
    gr = grp.getgrgid(pw.pw_gid)
    shell = pw.pw_shell or "/bin/sh"
    return HostUser(
        username=pw.pw_name,
        uid=pw.pw_uid,
        gid=pw.pw_gid,
        group=gr.gr_name,
        home=Path(pw.pw_dir),
        shell=shell,
    )


def _host_user_from_env() -> HostUser | None:
    """When Athena is launched with ``sudo`` but never installed as a service
    (``sudo athena serve``), the installing user is in ``SUDO_USER``. Validate it
    instead of guessing a UID. Root-only: returns None when not root or unset."""
    if not callable(getattr(os, "geteuid", None)) or os.geteuid() != 0:
        return None
    sudo_user = os.environ.get("SUDO_USER")
    if not sudo_user:
        return None
    try:
        return _host_user_for_name(sudo_user)
    except KeyError:
        return None


def resolve_host_user() -> HostUser | None:
    """The user Athena and its terminal should run as.

    Non-root: the current user (the service runs as the installing user). Root:
    the recorded installing user, falling back to the user who invoked sudo
    (``SUDO_USER``) when the record is missing, e.g. a manual ``sudo athena
    serve``. Never a guessed UID; when nothing resolves, the terminal refuses
    and data is not chowned.
    """
    if not _posix() or not callable(getattr(os, "getuid", None)):
        return current_user()
    if os.geteuid() != 0:
        return current_user()
    return read_host_user() or _host_user_from_env()


def ensure_owner(path: Path) -> bool:
    """Chown ``path`` to the installing user when Athena runs as root with a record.

    Returns True when the path is owned by the right user (or was just changed).
    When there is no record or no permission it returns False and changes nothing:
    the old hard-coded UID 1000 is gone, because a different first user would get
    a data folder they can't use.
    """
    user = resolve_host_user()
    if user is None:
        return False
    if _posix() and callable(getattr(os, "geteuid", None)) and os.geteuid() != 0:
        # Not root: we can only fix what we own. New files are already ours.
        try:
            st = os.stat(path)
        except OSError:
            return False
        if not callable(getattr(os, "getuid", None)):
            return False
        return os.getuid() == st.st_uid and os.getgid() == st.st_gid
    if not callable(getattr(os, "chown", None)):
        return False
    try:
        os.chown(path, user.uid, user.gid)
        return True
    except OSError as exc:
        log.warning("couldn't chown %s to %s: %s", path, user.username, exc)
        return False


def make_shared(path: Path) -> bool:
    """Let every local user read/write a directory (app data, which containers use
    under their own user ids)."""
    if not _posix():
        # Windows ACLs are per-user/profile; Athena's data is under the service
        # account's profile, so "all OS users" isn't a safe default there.
        return False
    try:
        os.chmod(path, SHARED_DIR_MODE)
        return True
    except OSError as exc:
        log.warning("couldn't make %s shared: %s", path, exc)
        return False


def make_private(path: Path, *, directory: bool) -> bool:
    """Owner-only mode for the database, secret key, settings and logs."""
    mode = PRIVATE_DIR_MODE if directory else PRIVATE_FILE_MODE
    try:
        os.chmod(path, mode)
        return True
    except OSError as exc:
        log.warning("couldn't restrict %s: %s", path, exc)
        return False


def make_user_folder_private(path: Path) -> None:
    """Give a user's "My files" folder to the installing user, closed to other OS
    accounts. What's inside keeps its modes: nobody else can reach it."""
    if not _posix() or path.is_symlink():
        return
    ensure_owner(path)
    make_private(path, directory=True)


def secure_user_folders(data_dir: Path) -> None:
    """Close folders left open to every account (earlier versions, restored backups)."""
    for path in (data_dir / "users").glob("*/files"):
        if path.is_dir():
            make_user_folder_private(path)


def prepare_data_dir(data_dir: Path) -> None:
    """Make the data root traversable and the private entries private.

    Called at startup before the database is opened. The root is 0755 (not 0700:
    other users must be able to traverse it to reach the shared app-data folders),
    while the database/settings/secret/logs are owner-only.
    """
    if not _posix():
        return
    try:
        st = data_dir.stat()
    except OSError:
        return
    if not data_dir.is_dir():
        return
    user = resolve_host_user()
    if user is None:
        # Root with no recorded installing user: leave the modes alone and say so
        # in the terminal instead of guessing a UID.
        log.warning(
            "Athena runs as root and %s has no valid installing-user record; "
            "run the installer as your user so the terminal and data ownership are right",
            HOST_USER_RECORD,
        )
        return
    if callable(getattr(os, "geteuid", None)) and os.geteuid() != 0:
        if not callable(getattr(os, "getuid", None)) or os.getuid() != st.st_uid:
            log.warning("Athena can't take ownership of %s (run by %s)", data_dir, st.st_uid)
            return
    elif st.st_uid != user.uid:
        # Root with a record: the data belongs to the installing user.
        try:
            os.chown(data_dir, user.uid, user.gid)
        except OSError as exc:
            log.warning("couldn't chown %s to %s: %s", data_dir, user.username, exc)
            return
    with contextlib.suppress(OSError):
        os.chmod(data_dir, DATA_ROOT_MODE)
    for name, _is_dir in (("logs", True), ("updates", True), ("rclone", True), ("backup", True)):
        path = data_dir / name
        if path.is_dir():
            make_private(path, directory=True)
    for name in ("athena.db", "secret.key", "athena.json"):
        path = data_dir / name
        if path.is_file():
            make_private(path, directory=False)
    secure_user_folders(data_dir)
