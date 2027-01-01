import os
import stat
from pathlib import Path

import pytest

from athena import install_ownership as ownership

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX ownership")


def as_root(monkeypatch: pytest.MonkeyPatch, prefix: Path) -> list[tuple[str, int, int]]:
    owned: list[tuple[str, int, int]] = []
    monkeypatch.setattr(ownership.sys, "platform", "linux")
    monkeypatch.setattr(ownership.sys, "prefix", str(prefix))
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(os, "lchown", lambda p, u, g: owned.append((str(p), u, g)), raising=False)
    return owned


@posix
def test_takes_the_code_dir_back_without_following_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "data"
    outside.mkdir()
    (outside / "keep").write_text("x")
    (outside / "keep").chmod(0o666)
    code = tmp_path / "opt"
    venv = code / "tools" / "athena-server"
    venv.mkdir(parents=True)
    (venv / "athena").write_text("x")
    (venv / "athena").chmod(0o777)
    (code / "out").symlink_to(outside)
    owned = as_root(monkeypatch, venv)

    ownership.lock_code_dir(code)

    paths = {os.path.normpath(p) for p, uid, gid in owned if (uid, gid) == (0, 0)}
    assert {str(code), str(venv), str(venv / "athena"), str(code / "out")} <= paths
    assert not any(p.startswith(str(outside)) for p in paths)
    assert stat.S_IMODE((venv / "athena").stat().st_mode) == 0o755
    assert stat.S_IMODE((outside / "keep").stat().st_mode) == 0o666


@posix
def test_leaves_another_install_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "opt").mkdir()
    owned = as_root(monkeypatch, tmp_path / "dev-venv")
    ownership.lock_code_dir(tmp_path / "opt")
    assert owned == []


def test_root_uses_its_own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    as_root(monkeypatch, tmp_path)
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setenv("XDG_CONFIG_HOME", "/home/alice/.config")
    ownership.use_root_home()
    assert os.environ["HOME"] == "/root"
    assert "XDG_CONFIG_HOME" not in os.environ
