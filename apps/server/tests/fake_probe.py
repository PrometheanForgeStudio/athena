"""A scripted Probe for detection tests: describe a host, get deterministic answers."""

from dataclasses import dataclass, field
from pathlib import Path

from athena.platform.capabilities import OsName
from athena.platform.probe import Probe, RunResult


@dataclass
class FakeProbe(Probe):
    os: OsName = "linux"
    binaries: dict[str, str] = field(default_factory=dict)
    """name -> path, for `which`."""
    commands: dict[tuple[str, ...], RunResult] = field(default_factory=dict)
    """argv (with argv[0] as given) -> result. Unknown commands fail."""
    engines: dict[str, str] = field(default_factory=dict)
    """Docker API endpoint -> engine version."""
    paths: set[str] = field(default_factory=set)
    root: bool = False
    home_dir: Path = Path("/home/me")
    build: int = 26100
    http: dict[str, object] = field(default_factory=dict)
    """URL -> parsed JSON answer, for `http_json`."""
    env: dict[str, str] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)
    """path -> text, for `read_text`."""
    processes: list[tuple[int, str]] = field(default_factory=lambda: [(100, "python")])
    """(pid, name) of the process and its parents, for `ancestry`."""

    def which(self, name: str) -> str | None:
        return self.binaries.get(name)

    def run(self, argv: list[str], timeout: float = 5.0) -> RunResult:
        return self.commands.get(tuple(argv), RunResult(-1, "", "not scripted"))

    def exists(self, path: str | Path) -> bool:
        return str(path) in self.paths

    def real_path(self, path: str | Path) -> str:
        return str(path)  # the host's links and path separators aren't the scripted ones

    def read_text(self, path: str | Path, limit: int = 4096) -> str | None:
        text = self.files.get(str(path))
        return None if text is None else text[:limit]

    def home(self) -> Path:
        return self.home_dir

    def is_root(self) -> bool:
        return self.root

    def is_admin(self) -> bool:
        return self.root

    def ancestry(self) -> list[tuple[int, str]]:
        return list(self.processes)

    def windows_build(self) -> int:
        return self.build

    def http_json(self, url: str, timeout: float = 2.0) -> object | None:
        return self.http.get(url)

    def getenv(self, name: str) -> str | None:
        return self.env.get(name)

    def docker_version(self, endpoint: str, timeout: float = 2.0) -> str | None:
        return self.engines.get(endpoint)
