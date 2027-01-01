"""Windows package managers: WinGet, Scoop and Chocolatey.

Athena runs as the logged-in user on Windows (docs/design/platform.md, privilege model):
winget and Scoop install per user; Chocolatey installs machine-wide and needs an
elevated Athena. The fixtures for these are hand-written from the documented formats
(see tests/fixtures/packages/README.md).
"""

import asyncio
import json
import re

from athena.packages.base import (
    SEARCH_LIMIT,
    InstalledPackage,
    PackageDetails,
    PackageError,
    PackageField,
    PackageManager,
    PackageRef,
    PackageSource,
    UpgradablePackage,
    column_table,
    nonblank,
    parse_fields,
    split_description,
)

# ------------------------------------------------------------------ WinGet

_WINGET_NONE = "No package found"
_WINGET_FLAGS = ["--accept-source-agreements", "--disable-interactivity"]
# `source list` and `source remove` take no --accept-source-agreements: winget rejects the
# whole command.
_WINGET_SOURCE_FLAGS = ["--disable-interactivity"]


def _winget_rows(text: str) -> list[list[str]]:
    if _WINGET_NONE in text:
        return []
    # winget shortens long values with an ellipsis that doesn't survive decoding when its
    # output isn't UTF-8; it arrives as U+FFFD either way, so put the ellipsis back.
    text = text.replace("\ufffd", "…")
    # Footer lines ("1 upgrades available.") have no Id column.
    return [c for c in column_table(text, min_columns=4) if len(c) >= 3 and c[1]]


def parse_winget_search(text: str) -> list[PackageRef]:
    """Name, Id, Version, [Match,] Source. Columns are positional, so a localized
    header still parses."""
    out = []
    for cells in _winget_rows(text):
        out.append(
            PackageRef(
                name=cells[1],
                title=cells[0] or None,
                version=cells[2] or None,
                source=cells[-1] if len(cells) >= 4 else None,
            )
        )
    return out


def parse_winget_list(text: str) -> tuple[list[InstalledPackage], list[UpgradablePackage]]:
    """`winget list` / `winget upgrade`: Name, Id, Version, Available, Source."""
    installed, upgradable = [], []
    for cells in _winget_rows(text):
        cells = (cells + [""] * 5)[:5]
        title, pkg_id, version, available, source = cells
        installed.append(
            InstalledPackage(
                name=pkg_id, title=title or None, version=version or None, source=source or None
            )
        )
        if available:
            upgradable.append(
                UpgradablePackage(name=pkg_id, version=version or None, latest=available)
            )
    return installed, upgradable


WINGET_FIELDS = {
    "version", "publisher", "publisher url", "author", "moniker", "description", "homepage",
    "license", "license url", "tags", "release notes", "installer", "privacy url", "copyright",
}  # fmt: skip
_WINGET_FOUND = re.compile(r"^Found (?P<title>.+?) \[(?P<id>[^\]]+)\]\s*$", re.M)


def parse_winget_show(text: str, name: str) -> PackageDetails:
    """`winget show --id X --exact`. Field names are English: winget localizes them, so on
    another display language only the title and id are known (the UI still shows them)."""
    found = _WINGET_FOUND.search(text)
    f = parse_fields(text, WINGET_FIELDS)
    tags = " ".join(f.get("tags", "").split())
    summary, long = split_description(f.get("description"))
    return PackageDetails(
        name=found.group("id") if found else name,
        title=found.group("title") if found else None,
        version=f.get("version"),
        summary=summary,
        description=long,
        homepage=f.get("homepage") or f.get("publisher url"),
        license=f.get("license"),
        maintainer=f.get("publisher") or f.get("author"),
        extra=[PackageField(label="tags", value=tags)] if tags else [],
    )


WINGET_RETRY_SECONDS = 1.0


class Winget(PackageManager):
    id = "winget"
    supports_sources = True
    label = "WinGet"
    logo_url = "https://github.com/microsoft.png"
    icon_hosts = ("githubusercontent.com",)  # where github.com redirects avatars

    async def _read(self, argv: list[str], what: str) -> str:
        result = await self._run(argv, self.env)
        # winget sometimes fails with an internal error and works right after (seen when
        # the Packages page runs several reads at once): try once more. -1 is our own
        # "didn't start or timed out", not worth waiting for twice.
        if result.code not in (0, -1) and _WINGET_NONE not in result.stdout:
            await asyncio.sleep(WINGET_RETRY_SECONDS)
            result = await self._run(argv, self.env)
        # winget exits non-zero when nothing matches; that's an empty list, not an error.
        if result.code != 0 and _WINGET_NONE not in result.stdout:
            raise PackageError(f"{what} failed: exit code {result.code}")
        return result.stdout

    async def search(self, query: str) -> list[PackageRef]:
        found, installed = await asyncio.gather(
            self._read(["winget", "search", "--query", query, *_WINGET_FLAGS], "winget search"),
            self.installed(),
        )
        results = parse_winget_search(found)[:SEARCH_LIMIT]
        names = {p.name for p in installed}
        for r in results:
            r.installed = r.name in names
        return results

    async def details(self, name: str, source: str | None = None) -> PackageDetails:
        out = await self._read(
            ["winget", "show", "--id", name, "--exact", *_WINGET_FLAGS], "winget show"
        )
        return parse_winget_show(out, name)

    async def installed(self) -> list[InstalledPackage]:
        return parse_winget_list(
            await self._read(["winget", "list", *_WINGET_FLAGS], "winget list")
        )[0]

    async def upgradable(self) -> list[UpgradablePackage]:
        out = await self._read(["winget", "upgrade", *_WINGET_FLAGS], "winget upgrade")
        return parse_winget_list(out)[1]

    def _target(self, name: str) -> list[str]:
        return ["--id", name, "--exact", "--silent", *_WINGET_FLAGS]

    async def list_sources(self) -> "list[PackageSource]":
        from athena.packages.base import PackageSource

        out = await self._read(
            ["winget", "source", "list", *_WINGET_SOURCE_FLAGS], "winget source list"
        )
        sources = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].lower() not in ("name",):
                sources.append(
                    PackageSource(name=parts[0], url=parts[1] if len(parts) > 1 else None)
                )
        return sources

    def add_source_argv(self, name: str, url: str | None = None) -> list[str]:
        argv = ["winget", "source", "add", "--name", name, *_WINGET_FLAGS]
        if url:
            argv += ["--arg", url]
        return argv

    def remove_source_argv(self, name: str) -> list[str]:
        return ["winget", "source", "remove", "--name", name, *_WINGET_SOURCE_FLAGS]

    def install_argv(self, name: str, source: str | None = None) -> list[str]:
        return ["winget", "install", *self._target(name), "--accept-package-agreements"]

    def uninstall_argv(self, name: str) -> list[str]:
        return ["winget", "uninstall", *self._target(name)]

    def upgrade_argv(self, name: str | None) -> list[str]:
        if name:
            return ["winget", "upgrade", *self._target(name), "--accept-package-agreements"]
        return [
            "winget",
            "upgrade",
            "--all",
            "--silent",
            "--accept-package-agreements",
            *_WINGET_FLAGS,
        ]


# ------------------------------------------------------------------ Scoop


def parse_scoop_search(text: str) -> list[PackageRef]:
    """Name, Version, Source, Binaries (PowerShell table with a dashes row)."""
    return [
        PackageRef(name=c[0], version=c[1] or None, source=c[2] or None)
        for c in column_table(text, min_columns=3)
        if len(c) >= 3 and c[0]
    ]


def parse_scoop_export(text: str) -> list[InstalledPackage]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise PackageError("scoop export returned something that isn't JSON") from exc
    return [
        InstalledPackage(name=a["Name"], version=a.get("Version"), source=a.get("Source"))
        for a in data.get("apps", [])
        if a.get("Name")
    ]


def parse_scoop_status(text: str) -> list[UpgradablePackage]:
    """Name, Installed Version, Latest Version, Missing Dependencies, Info."""
    return [
        UpgradablePackage(name=c[0], version=c[1] or None, latest=c[2] or None)
        for c in column_table(text, min_columns=3)
        if len(c) >= 3 and c[0] and c[2]
    ]


SCOOP_FIELDS = {
    "name", "description", "version", "website", "license", "installed", "binaries", "notes",
    "updated by", "shortcuts",
}  # fmt: skip


def parse_scoop_info(text: str, name: str) -> PackageDetails:
    """`scoop info name`: `Key : value` lines."""
    f = parse_fields(text, SCOOP_FIELDS, flush_left=True)
    return PackageDetails(
        name=f.get("name") or name,
        version=f.get("version"),
        summary=f.get("description"),
        homepage=f.get("website"),
        license=f.get("license"),
        installed=bool(f.get("installed")),
        installed_version=f.get("installed") or None,
        extra=[
            PackageField(label=k, value=f[k])
            for k in ("binaries", "shortcuts", "notes")
            if f.get(k)
        ],
    )


class Scoop(PackageManager):
    id = "scoop"
    supports_sources = True
    label = "Scoop"
    logo_url = "https://scoop.sh/favicon.ico"
    can_refresh = True

    async def search(self, query: str) -> list[PackageRef]:
        found, installed = await asyncio.gather(
            self.run(["scoop", "search", query], "scoop search"), self.installed()
        )
        results = parse_scoop_search(found)[:SEARCH_LIMIT]
        names = {p.name for p in installed}
        for r in results:
            r.installed = r.name in names
        return results

    async def details(self, name: str, source: str | None = None) -> PackageDetails:
        return parse_scoop_info(await self.run(["scoop", "info", name], "scoop info"), name)

    async def installed(self) -> list[InstalledPackage]:
        return parse_scoop_export(await self.run(["scoop", "export"], "scoop export"))

    async def upgradable(self) -> list[UpgradablePackage]:
        return parse_scoop_status(await self.run(["scoop", "status"], "scoop status"))

    def install_argv(self, name: str, source: str | None = None) -> list[str]:
        return ["scoop", "install", f"{source}/{name}" if source else name]

    def uninstall_argv(self, name: str) -> list[str]:
        return ["scoop", "uninstall", name]

    def upgrade_argv(self, name: str | None) -> list[str]:
        return ["scoop", "update", name or "*"]

    def refresh_argv(self) -> list[str]:
        return ["scoop", "update"]

    async def list_sources(self) -> "list[PackageSource]":
        from athena.packages.base import PackageSource

        out = await self.run(["scoop", "bucket", "list"], "scoop bucket list")
        sources = []
        for line in out.splitlines():
            name = line.strip()
            if name and not name.startswith("Name"):
                sources.append(PackageSource(name=name))
        return sources

    def add_source_argv(self, name: str, url: str | None = None) -> list[str]:
        argv = ["scoop", "bucket", "add", name]
        if url:
            argv.append(url)
        return argv

    def remove_source_argv(self, name: str) -> list[str]:
        return ["scoop", "bucket", "rm", name]


# ------------------------------------------------------------------ Chocolatey


def _pipe_rows(text: str, columns: int) -> list[list[str]]:
    rows = []
    for line in nonblank(text):
        cells = line.split("|")
        if len(cells) >= columns:
            rows.append([c.strip() for c in cells])
    return rows


def parse_choco_search(text: str) -> list[PackageRef]:
    return [PackageRef(name=c[0], version=c[1] or None) for c in _pipe_rows(text, 2)]


def parse_choco_list(text: str) -> list[InstalledPackage]:
    return [InstalledPackage(name=c[0], version=c[1] or None) for c in _pipe_rows(text, 2)]


def parse_choco_outdated(text: str) -> list[UpgradablePackage]:
    return [
        UpgradablePackage(name=c[0], version=c[1] or None, latest=c[2] or None)
        for c in _pipe_rows(text, 3)
    ]


CHOCO_FIELDS = {
    "title", "tags", "software site", "software license", "summary", "description",
    "release notes", "package url",
}  # fmt: skip
_CHOCO_HEAD = re.compile(r"^(?P<name>\S+) (?P<version>\d\S*)(?: \[.*\])?\s*$", re.M)


def parse_choco_info(text: str, name: str) -> PackageDetails:
    """`choco info name` (the human output; `--limit-output` has only name and version)."""
    head = _CHOCO_HEAD.search(text)
    f = parse_fields(text, CHOCO_FIELDS)
    title = f.get("title", "").split(" | ")[0].strip() or None
    summary = f.get("summary") or None
    return PackageDetails(
        name=head.group("name") if head else name,
        title=title,
        version=head.group("version") if head else None,
        summary=summary,
        description=f.get("description") or None,
        homepage=f.get("software site"),
        license=f.get("software license"),
        extra=[PackageField(label="tags", value=f["tags"])] if f.get("tags") else [],
    )


class Choco(PackageManager):
    id = "choco"
    label = "Chocolatey"
    logo_url = "https://community.chocolatey.org/favicon.ico"
    note = "Chocolatey installs for all users, so Athena must run as an administrator."
    _Y = ("-y", "--no-progress")

    async def search(self, query: str) -> list[PackageRef]:
        found, installed = await asyncio.gather(
            self.run(["choco", "search", query, "--limit-output"], "choco search"),
            self.installed(),
        )
        results = parse_choco_search(found)[:SEARCH_LIMIT]
        names = {p.name.lower() for p in installed}
        for r in results:
            r.installed = r.name.lower() in names
        return results

    async def details(self, name: str, source: str | None = None) -> PackageDetails:
        return parse_choco_info(await self.run(["choco", "info", name], "choco info"), name)

    async def installed(self) -> list[InstalledPackage]:
        return parse_choco_list(await self.run(["choco", "list", "--limit-output"], "choco list"))

    async def upgradable(self) -> list[UpgradablePackage]:
        # With enhanced exit codes on, 2 means "some packages are outdated".
        out = await self.run(["choco", "outdated", "--limit-output"], "choco outdated", (0, 2))
        return parse_choco_outdated(out)

    def install_argv(self, name: str, source: str | None = None) -> list[str]:
        return ["choco", "install", name, *self._Y]

    def uninstall_argv(self, name: str) -> list[str]:
        return ["choco", "uninstall", name, *self._Y]

    def upgrade_argv(self, name: str | None) -> list[str]:
        return ["choco", "upgrade", name or "all", *self._Y]
