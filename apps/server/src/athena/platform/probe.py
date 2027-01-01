"""Low-level, never-raising host probes.

Detection code only talks to the host through `Probe`, so tests can swap in a fake
and cover every OS from any OS.
"""

import json
import logging
import os
import platform
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from athena.platform.capabilities import OsName

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 5.0


@dataclass(frozen=True)
class RunResult:
    code: int
    """Exit code, or -1 if the command couldn't run or timed out."""
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.code == 0

    @property
    def first_line(self) -> str:
        return next((ln.strip() for ln in self.stdout.splitlines() if ln.strip()), "")


def current_os() -> OsName:
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "darwin"
    return "windows"


def os_version(os_name: OsName) -> str:
    if os_name == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    if os_name == "windows":
        return f"Windows {platform.release()} (build {platform.version()})"
    try:
        return platform.freedesktop_os_release().get("PRETTY_NAME", f"Linux {platform.release()}")
    except OSError:
        return f"Linux {platform.release()}"


class Probe:
    """Real host access. Every method returns a value instead of raising."""

    def __init__(self) -> None:
        self.os: OsName = current_os()

    def which(self, name: str) -> str | None:
        return shutil.which(name)

    def run(self, argv: list[str], timeout: float = DEFAULT_TIMEOUT) -> RunResult:
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                stdin=subprocess.DEVNULL,
                # No console window flash when running under pythonw on Windows.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return RunResult(proc.returncode, proc.stdout, proc.stderr)
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("probe %s failed: %s", argv, exc)
            return RunResult(-1, "", str(exc))

    def exists(self, path: str | Path) -> bool:
        try:
            return Path(path).exists()
        except OSError:
            return False

    def real_path(self, path: str | Path) -> str:
        """`path` with links resolved (where a Homebrew link really points)."""
        try:
            return str(Path(path).resolve())
        except OSError:
            return str(path)

    def read_text(self, path: str | Path, limit: int = 4096) -> str | None:
        """The start of a small text file (sysfs, /proc), or None when it can't be read."""
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read(limit)
        except OSError:
            return None

    def home(self) -> Path:
        return Path.home()

    def is_root(self) -> bool:
        geteuid = getattr(os, "geteuid", None)
        return bool(geteuid and geteuid() == 0)

    def sudo_blocked(self) -> bool:
        """True when sudo can't give this Linux process root, whatever the password: it runs
        with "no new privileges", or its capability bounding set lacks CAP_SETUID or
        CAP_SETGID (the Linux service unit of older releases)."""
        if self.os != "linux":
            return False
        status = self.read_text("/proc/self/status", 65536) or ""
        fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
        if fields.get("NoNewPrivs", "").strip() == "1":
            return True
        try:
            bounding = int(fields["CapBnd"], 16)
        except (KeyError, ValueError):
            return False
        needed = 1 << 6 | 1 << 7  # CAP_SETGID, CAP_SETUID
        return bounding & needed != needed

    def is_admin(self) -> bool:
        """Running elevated: root on Linux and macOS, an administrator token on Windows."""
        if self.os == "windows":
            try:
                import ctypes

                return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
            except (AttributeError, OSError):
                return False
        return self.is_root()

    def ancestry(self) -> list[tuple[int, str]]:
        """(pid, process name) of this process and its parents, nearest first."""
        import psutil

        try:
            me = psutil.Process()
            return [(p.pid, p.name()) for p in (me, *me.parents())]
        except psutil.Error:
            return []

    def windows_build(self) -> int:
        try:
            return int(platform.version().split(".")[-1])
        except ValueError:
            return 0

    def getenv(self, name: str) -> str | None:
        return os.environ.get(name)

    def http_json(self, url: str, timeout: float = 2.0) -> object | None:
        """GET `url` and parse JSON, or None on any failure. For local services (Ollama)."""
        import urllib.request

        if not url.startswith(("http://", "https://")):
            return None
        try:
            with urllib.request.urlopen(url, timeout=timeout) as res:
                return json.loads(res.read(1024 * 1024))
        except (OSError, ValueError):
            return None

    def docker_version(self, endpoint: str, timeout: float = 2.0) -> str | None:
        """Engine version from `GET /version` on a Docker-compatible API, or None.

        `endpoint` is `unix:///path/to.sock` or `npipe:////./pipe/name`. Docker Engine,
        Colima, Podman and Rancher Desktop all expose this API.
        """
        request = b"GET /version HTTP/1.0\r\nHost: docker\r\n\r\n"
        try:
            if endpoint.startswith("unix://"):
                af_unix = getattr(socket, "AF_UNIX", None)
                if af_unix is None:
                    return None
                with socket.socket(af_unix, socket.SOCK_STREAM) as sock:
                    sock.settimeout(timeout)
                    sock.connect(endpoint.removeprefix("unix://"))
                    sock.sendall(request)
                    raw = b""
                    while chunk := sock.recv(65536):
                        raw += chunk
            elif endpoint.startswith("npipe://"):
                pipe = endpoint.removeprefix("npipe://").replace("/", "\\")
                with open(pipe, "r+b", buffering=0) as handle:
                    handle.write(request)
                    raw = handle.read(65536)
            else:
                return None
        except OSError:
            return None
        _, _, body = raw.partition(b"\r\n\r\n")
        try:
            return str(json.loads(body)["Version"])
        except (ValueError, KeyError, TypeError):
            return None
