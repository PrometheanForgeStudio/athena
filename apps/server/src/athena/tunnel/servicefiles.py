"""Private files for the tunnel auto-start services (the tunnel's auth token).

The token never goes in a unit file, a plist or a command line (those are readable by
other users or visible in `ps`). It is written to a file only its owner can read, and
the service is pointed at that file.
"""

import os
import platform
from pathlib import Path


def needs_sudo() -> bool:
    """Whether changing a system service takes the admin's password: Linux, not root."""
    geteuid = getattr(os, "geteuid", None)
    return platform.system().lower() == "linux" and bool(geteuid and geteuid() != 0)


def unit_user_line() -> str:
    """The `User=` of a tunnel unit: the tunnel needs no more rights than Athena has."""
    if not needs_sudo():
        return ""
    import pwd

    return f"User={pwd.getpwuid(os.geteuid()).pw_name}\n"


def private_dir() -> Path:
    """Where the service reads its secret files; created owner-only on Unix."""
    system = platform.system().lower()
    if system == "windows":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        path = base / "Athena"
    elif system == "darwin":
        path = Path.home() / "Library" / "Application Support" / "Athena"
    else:
        # A normal user can't write /etc, and its service runs as that user anyway.
        path = Path("/etc/athena") if not needs_sudo() else Path.home() / ".config" / "athena"
    path.mkdir(parents=True, exist_ok=True)
    if system != "windows":
        path.chmod(0o700)
    return path


def write_private(path: Path, text: str) -> None:
    """Write `text` to `path` readable by the owner only (mode 0600; on Windows the
    folder under %LOCALAPPDATA% is already limited to the user by its ACL)."""
    path.unlink(missing_ok=True)  # a leftover file may have looser permissions
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    if platform.system().lower() != "windows":
        path.chmod(0o600)


def remove_private(path: Path) -> None:
    path.unlink(missing_ok=True)


def windows_command(argv: list[str]) -> str:
    """One `schtasks /TR` string; each part quoted so paths with spaces work."""
    return " ".join(f'"{a}"' for a in argv)
