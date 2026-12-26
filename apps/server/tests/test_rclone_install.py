"""Installing rclone from the Cloud storage page. Nothing is downloaded."""

import asyncio
import hashlib
import io
import platform
import zipfile

import httpx2
import pytest

from athena.cloud import install
from athena.downloads import DownloadError


@pytest.mark.parametrize(
    ("system", "machine", "asset"),
    [
        ("Linux", "x86_64", "linux-amd64"),
        ("Linux", "armv7l", "linux-arm-v7"),
        ("Darwin", "arm64", "osx-arm64"),
        ("Windows", "AMD64", "windows-amd64"),
    ],
)
def test_asset_for_each_host(system, machine, asset):
    assert install.asset_for(system, machine) == f"rclone-v{install.VERSION}-{asset}.zip"


def test_asset_for_unknown_cpu():
    with pytest.raises(DownloadError):
        install.asset_for("Linux", "mips")


def test_checksums_are_whole_sha256():
    assert all(len(digest) == 64 for digest in install.CHECKSUMS.values())


def test_install_unpacks_the_program(tmp_path, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    asset = install.asset_for("Linux", "x86_64")
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr(f"{asset.removesuffix('.zip')}/rclone", b"program")
    body = packed.getvalue()
    monkeypatch.setitem(install.CHECKSUMS, asset, hashlib.sha256(body).hexdigest())
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, content=body))

    binary = asyncio.run(install.install_rclone(tmp_path, transport=transport))

    assert binary == tmp_path / "bin" / "rclone"
    assert binary.read_bytes() == b"program"
