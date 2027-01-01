"""Per-OS service definitions."""

import os
import plistlib
import sys
from pathlib import Path

from athena.config import default_data_dir
from athena.service.plan import MakeDir, Plan, RemoveFile, Run, ServiceSpec, WriteFile

SERVICE_NAME = "athena"
LAUNCHD_LABEL = "io.github.tiagozaccaro.athena"
WINDOWS_TASK = "Athena"
SYSTEMD_UNIT = Path("/etc/systemd/system/athena.service")
# schtasks limits the /TR command line to 261 characters.
WINDOWS_TR_MAX = 261


class UnsupportedPlatformError(RuntimeError):
    pass


def _posix(path: Path) -> str:
    """systemd and launchd always take POSIX paths, even when the plan is built elsewhere."""
    return path.as_posix()


def _serve_args(
    spec: ServiceSpec, *, include_defaults: bool = True, posix: bool = False
) -> list[str]:
    # No --port: the port lives in athena.json (`service install --port` saves it there),
    # so editing the file is enough to change it.
    args = ["-m", "athena", "serve"]
    if include_defaults or spec.data_dir != default_data_dir():
        args += ["--data-dir", _posix(spec.data_dir) if posix else str(spec.data_dir)]
    return args


# ---------------------------------------------------------------- Linux (systemd)


def _systemd_quote(arg: str) -> str:
    # systemd expands %specifiers and $VARIABLES in ExecStart= even inside quotes, so a
    # path containing them must double the character. Quotes need quoting around them.
    arg = arg.replace("%", "%%").replace("$", "$$")
    if any(c in arg for c in " \t\"'\\;"):
        return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return arg


def systemd_unit(spec: ServiceSpec) -> str:
    argv = [_posix(spec.python), *_serve_args(spec, posix=True)]
    exec_start = " ".join(_systemd_quote(a) for a in argv)
    lines = [
        "[Unit]",
        "Description=Athena home server",
        "Documentation=https://github.com/PrometheanForgeStudio/athena",
        "After=network-online.target docker.service",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={exec_start}",
        "Restart=on-failure",
        "RestartSec=5",
        "Environment=PYTHONUNBUFFERED=1",
    ]
    if spec.user:
        lines.append(f"User={spec.user}")
    if spec.group:
        lines.append(f"Group={spec.group}")
    if spec.supplementary_groups:
        lines.append(f"SupplementaryGroups={' '.join(spec.supplementary_groups)}")
    if spec.user:
        lines.append("AmbientCapabilities=CAP_NET_BIND_SERVICE")
        # No CapabilityBoundingSet: it would also bind sudo, which Athena uses (with the
        # admin's password, per action) for SMB shares and system packages.
    lines += ["", "[Install]", "WantedBy=multi-user.target", ""]
    return "\n".join(lines)


def _linux_install(spec: ServiceSpec) -> Plan:
    return Plan(
        f"Installing systemd service {SYSTEMD_UNIT.name}",
        [
            MakeDir(spec.data_dir),
            WriteFile(SYSTEMD_UNIT, systemd_unit(spec)),
            Run(["systemctl", "daemon-reload"]),
            Run(["systemctl", "enable", "--now", SERVICE_NAME]),
            # Pick up a new version when reinstalling over a running service.
            Run(["systemctl", "restart", SERVICE_NAME]),
        ],
    )


def _linux_uninstall() -> Plan:
    return Plan(
        f"Removing systemd service {SYSTEMD_UNIT.name}",
        [
            Run(["systemctl", "disable", "--now", SERVICE_NAME], ignore_errors=True),
            RemoveFile(SYSTEMD_UNIT),
            Run(["systemctl", "daemon-reload"]),
        ],
    )


def _linux_status() -> Plan:
    return Plan(
        "systemd service status", [Run(["systemctl", "status", "--no-pager", SERVICE_NAME])]
    )


# ---------------------------------------------------------------- macOS (launchd)


def launchd_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def launchd_plist(spec: ServiceSpec) -> str:
    logs = spec.data_dir / "logs"
    data = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [_posix(spec.python), *_serve_args(spec, posix=True)],
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": _posix(logs / "athena.log"),
        "StandardErrorPath": _posix(logs / "athena.log"),
        # launchd starts with a minimal PATH; Colima and Docker live in Homebrew.
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONUNBUFFERED": "1",
        },
    }
    return plistlib.dumps(data).decode()


def launchd_domain() -> str:
    getuid = getattr(os, "getuid", None)  # POSIX only; plans are also built in tests on Windows
    return f"gui/{getuid() if getuid else 0}"


LAUNCHD_BOOTOUT_WAIT_SECONDS = 30


def _launchd_bootout() -> Run:
    """Unload the agent and wait until launchd has really let go of it.

    `launchctl bootout` returns before the agent is gone (the server takes a few seconds
    to shut down), and a `bootstrap` right after fails with "5: Input/output error".
    That broke every reinstall over a running agent: upgrades and service restarts.
    """
    target = f"{launchd_domain()}/{LAUNCHD_LABEL}"
    tries = LAUNCHD_BOOTOUT_WAIT_SECONDS * 2
    script = (
        f"launchctl bootout {target} 2>/dev/null; i=0; "
        f"while launchctl print {target} >/dev/null 2>&1 && [ $i -lt {tries} ]; "
        "do sleep 0.5; i=$((i+1)); done"
    )
    return Run(["/bin/sh", "-c", script], ignore_errors=True)


def _darwin_install(spec: ServiceSpec) -> Plan:
    plist = launchd_plist_path()
    return Plan(
        f"Installing launchd agent {LAUNCHD_LABEL}",
        [
            MakeDir(spec.data_dir / "logs"),
            WriteFile(plist, launchd_plist(spec)),
            # Replace a previously loaded agent (fails harmlessly if none is loaded).
            _launchd_bootout(),
            Run(["launchctl", "bootstrap", launchd_domain(), str(plist)]),
        ],
    )


def _darwin_uninstall() -> Plan:
    return Plan(
        f"Removing launchd agent {LAUNCHD_LABEL}",
        [
            _launchd_bootout(),
            RemoveFile(launchd_plist_path()),
        ],
    )


def _darwin_status() -> Plan:
    return Plan(
        "launchd agent status",
        [Run(["launchctl", "print", f"{launchd_domain()}/{LAUNCHD_LABEL}"])],
    )


# ---------------------------------------------------------------- Windows (Task Scheduler)


def windows_task_command(spec: ServiceSpec) -> str:
    # pythonw.exe runs without a console window at logon.
    pythonw = spec.python.with_name("pythonw.exe")
    args = _serve_args(spec, include_defaults=False)
    command = " ".join([f'"{pythonw}"', *(f'"{a}"' if " " in a else a for a in args)])
    if len(command) > WINDOWS_TR_MAX:
        raise UnsupportedPlatformError(
            f"Scheduled Task command is {len(command)} characters; Windows allows "
            f"{WINDOWS_TR_MAX}. Install Athena to a shorter path or use the default data dir."
        )
    return command


# `schtasks /End` only kills the process the task started. In a venv that's CPython's
# venv launcher, which runs the real interpreter as a child, so the server would keep
# its port and lock the install directory. Stop every service interpreter and wait for
# it to exit. Only the logon task runs under pythonw.exe; a dev server (athena.exe or
# python.exe) is left alone.
WINDOWS_STOP_SERVER = (
    "$p = @(Get-CimInstance Win32_Process | Where-Object { "
    "$_.Name -eq 'pythonw.exe' -and $_.CommandLine -like '*-m athena serve*' }); "
    "$p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; "
    "$p | ForEach-Object { "
    "Wait-Process -Id $_.ProcessId -Timeout 15 -ErrorAction SilentlyContinue }"
)


def _windows_stop() -> list[Run]:
    return [
        Run(["schtasks", "/End", "/TN", WINDOWS_TASK], ignore_errors=True),
        Run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_STOP_SERVER],
            ignore_errors=True,
        ),
    ]


def _windows_install(spec: ServiceSpec) -> Plan:
    return Plan(
        f"Installing Scheduled Task '{WINDOWS_TASK}' (starts at logon)",
        [
            MakeDir(spec.data_dir),
            # A reinstall (upgrade) must free the port before the new server starts.
            *_windows_stop(),
            Run(
                [
                    "schtasks",
                    "/Create",
                    "/TN",
                    WINDOWS_TASK,
                    "/TR",
                    windows_task_command(spec),
                    "/SC",
                    "ONLOGON",
                    "/RL",
                    "LIMITED",
                    "/F",
                ]
            ),
            Run(["schtasks", "/Run", "/TN", WINDOWS_TASK]),
        ],
    )


def _windows_uninstall() -> Plan:
    return Plan(
        f"Removing Scheduled Task '{WINDOWS_TASK}'",
        [
            *_windows_stop(),
            Run(["schtasks", "/Delete", "/TN", WINDOWS_TASK, "/F"], ignore_errors=True),
        ],
    )


def _windows_status() -> Plan:
    return Plan(
        "Scheduled Task status",
        [Run(["schtasks", "/Query", "/TN", WINDOWS_TASK, "/V", "/FO", "LIST"])],
    )


# ---------------------------------------------------------------- stop and start (self-update)
#
# The self-update helper stops the service, swaps the install and starts it again. These
# are the same commands `service install` uses, kept here so the per-OS logic lives in one
# tested place and the helper (which never imports athena) just runs the argv lists.


def _linux_stop() -> Plan:
    return Plan("Stopping the systemd service", [Run(["systemctl", "stop", SERVICE_NAME])])


def _linux_start() -> Plan:
    return Plan("Starting the systemd service", [Run(["systemctl", "start", SERVICE_NAME])])


def _darwin_stop() -> Plan:
    return Plan("Stopping the launchd agent", [_launchd_bootout()])


def _darwin_start() -> Plan:
    return Plan(
        "Starting the launchd agent",
        [
            _launchd_bootout(),  # a loaded agent has to go first, or bootstrap fails
            Run(["launchctl", "bootstrap", launchd_domain(), str(launchd_plist_path())]),
        ],
    )


def _windows_stop_plan() -> Plan:
    return Plan(f"Stopping Scheduled Task '{WINDOWS_TASK}'", list(_windows_stop()))


def _windows_start() -> Plan:
    return Plan(
        f"Starting Scheduled Task '{WINDOWS_TASK}'",
        [Run(["schtasks", "/Run", "/TN", WINDOWS_TASK])],
    )


# ---------------------------------------------------------------- dispatch


def _platform(platform: str | None) -> str:
    p = platform or sys.platform
    if p.startswith("linux"):
        return "linux"
    if p in ("darwin", "win32"):
        return p
    raise UnsupportedPlatformError(f"Service install isn't supported on {p}")


def build_install(spec: ServiceSpec, platform: str | None = None) -> Plan:
    return {"linux": _linux_install, "darwin": _darwin_install, "win32": _windows_install}[
        _platform(platform)
    ](spec)


def build_uninstall(platform: str | None = None) -> Plan:
    return {"linux": _linux_uninstall, "darwin": _darwin_uninstall, "win32": _windows_uninstall}[
        _platform(platform)
    ]()


def build_status(platform: str | None = None) -> Plan:
    return {"linux": _linux_status, "darwin": _darwin_status, "win32": _windows_status}[
        _platform(platform)
    ]()


def build_stop(platform: str | None = None) -> Plan:
    return {"linux": _linux_stop, "darwin": _darwin_stop, "win32": _windows_stop_plan}[
        _platform(platform)
    ]()


def build_start(platform: str | None = None) -> Plan:
    return {"linux": _linux_start, "darwin": _darwin_start, "win32": _windows_start}[
        _platform(platform)
    ]()
