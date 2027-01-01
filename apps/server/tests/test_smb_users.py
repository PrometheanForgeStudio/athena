"""Samba users, and editing shares in place."""

import os
import stat
import sys
from pathlib import Path

import pytest
from conftest import make_app, signed_in
from fake_probe import FakeProbe
from fastapi.testclient import TestClient

from athena.files import nfs, smb, smb_users
from athena.files.netshare import Elevation, ShareReloadFailed, elevated, run_command
from athena.platform.detect import detect
from athena.platform.store import CapabilityStore

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="uses shell scripts as fake tools")
PASSWORD = "s3cret-host-pw"
HEADERS = {"X-Host-Password": PASSWORD}
NEW_PASSWORD = "file-share-pw"


def _tool(folder: Path, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A Linux host: fake sudo, account and Samba tools that log what they're given."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    _tool(
        bin_dir,
        "sudo",
        f'read pw\n[ "$pw" = "{PASSWORD}" ] || {{ echo "Sorry, try again." >&2; exit 1; }}\n'
        'shift 4\nexec "$@"\n',
    )
    for name in ("useradd", "userdel", "systemctl", "exportfs"):
        _tool(bin_dir, name, f'echo "{name} $*" >> {log}\n')
    _tool(bin_dir, "smbpasswd", f'echo "smbpasswd $*" >> {log}\ncat >> {tmp_path / "stdin"}\n')
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    accounts = {"root": 0, "daemon": 1, "tiago": 1000}
    monkeypatch.setattr(smb_users, "_uid", accounts.get)
    monkeypatch.setattr(smb_users, "_made_by_athena", lambda _name: True)
    _tool(bin_dir, "pdbedit", 'echo "Username not found!" >&2; exit 255\n')
    monkeypatch.setattr(smb, "_owner", lambda _path: "tiago")
    monkeypatch.setattr(smb, "_home", lambda _name: tmp_path / "home")
    conf = tmp_path / "smb.conf"
    conf.write_text("[global]\n", encoding="utf-8")
    exports = tmp_path / "athena.exports"
    for fn in (smb.create_share, smb.update_share, smb.remove_share, smb_users.remove_user):
        monkeypatch.setitem(fn.__kwdefaults__, "conf", conf)
    monkeypatch.setattr(nfs, "LINUX", nfs.Flavor(exports, nfs.LINUX.render, lambda: None))
    monkeypatch.setattr(nfs, "flavor_for", lambda _provider: nfs.LINUX)

    probe = FakeProbe(binaries={"smbd": "/usr/sbin/smbd", "exportfs": "/usr/sbin/exportfs"})
    store = CapabilityStore(detector=lambda: detect(probe))
    with TestClient(make_app(tmp_path, store=store)) as client:
        signed_in(client)
        (tmp_path / "media").mkdir()
        body = {"name": "Media", "path": str(tmp_path / "media")}
        location = client.post("/api/files/locations", json=body).json()["id"]

        class Host:
            pass

        h = Host()
        h.accounts = accounts
        h.client, h.conf, h.exports, h.location, h.tmp = client, conf, exports, location, tmp_path
        h.calls = lambda: log.read_text(encoding="utf-8") if log.exists() else ""
        yield h


def _add(host, username: str):
    body = {"username": username, "password": NEW_PASSWORD}
    return host.client.post("/api/shares/smb/users", json=body, headers=HEADERS)


def test_a_new_name_gets_an_account_with_no_login(host) -> None:
    res = _add(host, "alex")
    assert res.status_code == 201, res.text
    assert res.json() == {"username": "alex", "created_account": True}
    assert "useradd --no-create-home --shell " in host.calls()
    assert "nologin" in host.calls()
    assert "smbpasswd -s -a alex" in host.calls()
    # smbpasswd reads the new password twice from stdin; it's never an argument.
    assert (host.tmp / "stdin").read_text() == f"{NEW_PASSWORD}\n{NEW_PASSWORD}\n"
    assert NEW_PASSWORD not in host.calls()


def test_an_existing_account_only_gets_a_samba_password(host) -> None:
    assert _add(host, "tiago").json()["created_account"] is False
    assert "useradd" not in host.calls()
    res = host.client.delete("/api/shares/smb/users/tiago", headers=HEADERS)
    assert res.status_code == 204, res.text
    assert "smbpasswd -x tiago" in host.calls()
    assert "userdel" not in host.calls()


@pytest.mark.parametrize("username", ["root", "daemon", "-x", "a b", "Alex"])
def test_system_accounts_and_odd_names_are_refused(host, username: str) -> None:
    assert _add(host, username).status_code in (400, 422)
    assert host.calls() == ""


def test_the_account_is_removed_again_if_samba_refuses(host) -> None:
    _tool(host.tmp / "bin", "smbpasswd", 'cat >/dev/null; echo "bad $*" >&2; exit 1\n')
    assert _add(host, "alex").status_code == 502
    assert "userdel alex" in host.calls()
    assert host.client.get("/api/shares/smb/users").json() == []


def test_a_password_needs_the_computers_password(host) -> None:
    body = {"username": "alex", "password": NEW_PASSWORD}
    assert host.client.post("/api/shares/smb/users", json=body).status_code == 403
    assert host.calls() == ""


def test_sudo_that_asks_nothing_does_not_leak_its_password_to_the_command(host) -> None:
    """With NOPASSWD sudo leaves the password line unread: it must not become the input."""
    _tool(host.tmp / "bin", "sudo", 'shift 4\nexec "$@"\n')
    with elevated(Elevation("sudo", PASSWORD)):
        run_command(["smbpasswd", "-s", "-a", "alex"], "set", input_text="one\ntwo\n")
    assert (host.tmp / "stdin").read_text() == "one\ntwo\n"


def test_a_failing_command_never_echoes_its_input(host) -> None:
    _tool(host.tmp / "bin", "smbpasswd", 'read a; echo "rejected $a" >&2; exit 1\n')
    with elevated(Elevation("sudo", PASSWORD)), pytest.raises(ShareReloadFailed) as info:
        run_command(["smbpasswd"], "set", input_text=f"{NEW_PASSWORD}\n")
    assert NEW_PASSWORD not in info.value.message


def test_editing_a_share_rewrites_its_section(host) -> None:
    for name in ("alex", "sam"):
        assert _add(host, name).status_code == 201
    share = {"location": host.location, "name": "media", "users": ["alex"]}
    res = host.client.post("/api/shares/smb", json=share, headers=HEADERS)
    assert res.status_code == 201, res.text
    text = host.conf.read_text(encoding="utf-8")
    assert "valid users = alex\n" in text and "force user = " in text

    edit = {"name": "films", "read_only": True, "users": ["alex", "sam"]}
    url = f"/api/shares/smb/{res.json()['id']}"
    res = host.client.put(url, json=edit, headers=HEADERS)
    assert res.status_code == 200, res.text
    assert res.json()["users"] == ["alex", "sam"]
    text = host.conf.read_text(encoding="utf-8")
    assert "[media]" not in text and text.count("[films]") == 1
    assert "read only = yes" in text and "valid users = alex sam\n" in text

    host.accounts.update(alex=1001, sam=1002)  # the fake useradd creates nothing
    # Removing one user takes them off the share; the last one is kept from opening it up.
    assert host.client.delete("/api/shares/smb/users/alex", headers=HEADERS).status_code == 204
    assert "valid users = sam\n" in host.conf.read_text(encoding="utf-8")
    assert "userdel alex" in host.calls()
    res = host.client.delete("/api/shares/smb/users/sam", headers=HEADERS)
    assert res.status_code == 409 and "films" in res.json()["detail"]


def test_a_guest_share_has_no_users_and_unknown_users_are_refused(host) -> None:
    share = {"location": host.location, "name": "media", "users": ["nobody-here"]}
    assert host.client.post("/api/shares/smb", json=share, headers=HEADERS).status_code == 400
    share["guest_ok"] = True
    res = host.client.post("/api/shares/smb", json=share, headers=HEADERS)
    assert res.status_code == 201 and res.json()["users"] == []
    assert "force user" not in host.conf.read_text(encoding="utf-8")


def test_an_edit_cannot_take_over_a_section_athena_did_not_make(host) -> None:
    host.conf.write_text("[global]\n[mine]\n   path = /mine\n", encoding="utf-8")
    share = {"location": host.location, "name": "media"}
    share_id = host.client.post("/api/shares/smb", json=share, headers=HEADERS).json()["id"]
    before = host.conf.read_text(encoding="utf-8")
    for name in ("mine", "global"):
        res = host.client.put(f"/api/shares/smb/{share_id}", json={"name": name}, headers=HEADERS)
        assert res.status_code in (400, 409), res.text
    assert host.conf.read_text(encoding="utf-8") == before


def test_editing_an_nfs_share(host) -> None:
    share = {"location": host.location, "clients": ["192.168.1.0/24"]}
    share_id = host.client.post("/api/shares/nfs", json=share, headers=HEADERS).json()["id"]
    edit = {"clients": ["10.0.0.5"], "read_only": True}
    res = host.client.put(f"/api/shares/nfs/{share_id}", json=edit, headers=HEADERS)
    assert res.status_code == 200, res.text
    assert res.json()["clients"] == ["10.0.0.5"]
    text = host.exports.read_text(encoding="utf-8")
    assert "10.0.0.5(ro," in text and "192.168.1.0" not in text
    missing = host.client.put("/api/shares/nfs/999", json=edit, headers=HEADERS)
    assert missing.status_code == 404


def test_a_samba_password_set_outside_athena_is_never_deleted(host) -> None:
    _tool(host.tmp / "bin", "pdbedit", "exit 0\n")
    assert _add(host, "tiago").status_code == 201
    assert host.client.delete("/api/shares/smb/users/tiago", headers=HEADERS).status_code == 204
    assert "smbpasswd -x" not in host.calls()


def test_editing_keeps_what_was_added_by_hand(host) -> None:
    share = {"location": host.location, "name": "media"}
    share_id = host.client.post("/api/shares/smb", json=share, headers=HEADERS).json()["id"]
    text = host.conf.read_text(encoding="utf-8")
    host.conf.write_text(
        text + "   hosts allow = 10.0.0.\n  [mine] \n   path = /mine\n", encoding="utf-8"
    )
    url = f"/api/shares/smb/{share_id}"
    assert host.client.put(url, json={"name": "films"}, headers=HEADERS).status_code == 200
    text = host.conf.read_text(encoding="utf-8")
    assert text.index("[films]") < text.index("hosts allow") < text.index("[mine]")
    assert host.client.delete(url, headers=HEADERS).status_code == 204
    text = host.conf.read_text(encoding="utf-8")
    assert "[films]" not in text and "hosts allow" not in text
    assert "  [mine] \n   path = /mine" in text


def test_users_cannot_be_chosen_for_the_owners_home(host, monkeypatch) -> None:
    assert _add(host, "alex").status_code == 201
    monkeypatch.setattr(smb, "_home", lambda _name: (host.tmp / "media").resolve())
    share = {"location": host.location, "name": "media", "users": ["alex"]}
    res = host.client.post("/api/shares/smb", json=share, headers=HEADERS)
    assert res.status_code == 400 and "sign-in files" in res.json()["detail"]
