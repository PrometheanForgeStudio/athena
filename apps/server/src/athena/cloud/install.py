"""Install rclone (MIT, rclone.org) for the Cloud storage page.

Athena pins one release and the SHA-256 of each archive (from the release's
`SHA256SUMS`); move both together. It goes to `<data-dir>/bin`, which `create_app` adds
to the end of PATH, so it needs no root and an rclone the host already has still wins.
"""

import asyncio
import platform
from pathlib import Path

import httpx2

from athena.downloads import (
    DownloadError,
    Log,
    extract_member,
    fetch_verified,
    quiet,
    write_executable,
)

VERSION = "1.76.1"

# Archive name -> SHA-256, copied from the release's SHA256SUMS.
CHECKSUMS = {
    "rclone-v1.76.1-linux-386.zip": (
        "a0fce142e66a6f380e1dfde7810d0ab37e8f5bc0399897491f4f208c555969c7"
    ),
    "rclone-v1.76.1-linux-amd64.zip": (
        "76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31"
    ),
    "rclone-v1.76.1-linux-arm-v7.zip": (
        "e50314809549402de2f8aa6173fb48d31af0f0c3bb05abebdd8a4cdbc3c5c05d"
    ),
    "rclone-v1.76.1-linux-arm64.zip": (
        "3eef4b7ed3f71f9d8c37ab63939caafb35f61441819bb91c53b4ce5c1181c698"
    ),
    "rclone-v1.76.1-osx-amd64.zip": (
        "e87e6578a46f1f4fc6c47f06cc998b738c6ef4499ead8409f1a85fef63386213"
    ),
    "rclone-v1.76.1-osx-arm64.zip": (
        "f8a11796fca19cf93e8f2ea9975c63ce976b48975af3f3ccf734441479eac292"
    ),
    "rclone-v1.76.1-windows-386.zip": (
        "7c54d5f4bbce65d766e6d407787ac0d6685ee7d8c7eeb5a488840463865ca812"
    ),
    "rclone-v1.76.1-windows-amd64.zip": (
        "dd427474e0cdb8bf1461c742340c893f153ec7bede92e5c1c80659248ec1dfa8"
    ),
    "rclone-v1.76.1-windows-arm64.zip": (
        "66b5f01604aa913284689a6b0c1111523c4d8317d47650232cf995a9fe50f805"
    ),
}

_ARCH = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "armv7l": "arm-v7",
    "i386": "386",
    "i686": "386",
    "x86": "386",
}


def asset_for(system: str, machine: str) -> str:
    """The release archive for this OS and CPU, or `DownloadError`."""
    name = system.lower().replace("darwin", "osx")
    asset = f"rclone-v{VERSION}-{name}-{_ARCH.get(machine.lower())}.zip"
    if asset not in CHECKSUMS:
        raise DownloadError(f"rclone has no release for {system} on {machine}")
    return asset


async def install_rclone(
    data_dir: Path,
    log_line: Log = quiet,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> Path:
    """Download rclone, check it and put it in Athena's `bin` folder."""
    system = platform.system()
    asset = asset_for(system, platform.machine())
    program = "rclone.exe" if system == "Windows" else "rclone"
    url = f"https://downloads.rclone.org/v{VERSION}/{asset}"
    archive = await fetch_verified(url, CHECKSUMS[asset], log_line=log_line, transport=transport)
    data = extract_member(archive, asset, f"{asset.removesuffix('.zip')}/{program}")
    binary = data_dir / "bin" / program
    await asyncio.to_thread(write_executable, binary, data)
    await log_line(f"Installed rclone {VERSION} at {binary}")
    return binary
