"""The web terminal: the pty wrapper on this OS, and the WebSocket's checks."""

import asyncio
import contextlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import make_app, signed_in
from fastapi.testclient import TestClient

from athena.api import terminal as terminal_api
from athena.containers.runtime import Runtime
from athena.platform.capabilities import Capability, CapabilityManifest
from athena.platform.store import CapabilityStore
from athena.terminal import shells
from athena.terminal.pty import PtySession

ENTER = "\r"


def py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


# ---------------------------------------------------------------- the pty itself


async def drain(pty: PtySession, until: str | None = None, timeout: float = 15) -> str:
    """Output until `until` shows up, or until the program exits."""
    out = ""

    async def loop() -> None:
        nonlocal out
        while (chunk := await pty.read()) is not None:
            out += chunk.decode("utf-8", "replace")
            if until and until in out:
                return

    await asyncio.wait_for(loop(), timeout)
    return out


def test_pty_output_and_exit_code() -> None:
    async def main() -> tuple[str, int]:
        pty = PtySession(py("print('hello from a pty'); raise SystemExit(3)"))
        try:
            return await drain(pty), await pty.wait()
        finally:
            await pty.close()

    out, code = asyncio.run(main())
    assert "hello from a pty" in out
    assert code == 3


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX preexec_fn")
def test_pty_drops_to_host_user_when_requested(monkeypatch) -> None:
    """PtySession passes a preexec_fn that drops to the recorded user only when
    drop_to is set; otherwise preexec_fn is None."""
    import asyncio

    from athena.host_user import HostUser

    user = HostUser("alice", 1234, 5678, "alice", Path("/home/alice"), "/bin/bash")
    captured = {}

    class FakeProc:
        pid = 1234

    def fake_popen(
        argv, *, stdin, stdout, stderr, cwd, env, start_new_session, close_fds, preexec_fn=None
    ) -> FakeProc:
        captured["preexec_fn"] = preexec_fn
        return FakeProc()

    monkeypatch.setattr("athena.terminal.pty.subprocess.Popen", fake_popen)

    async def main() -> None:
        nonlocal captured
        pty = PtySession(py("print('root shell')"), drop_to=user)
        assert captured["preexec_fn"] is not None
        first_preexec = captured["preexec_fn"]
        await pty.close()

        captured.clear()
        pty = PtySession(py("print('normal shell')"), drop_to=None)
        assert captured["preexec_fn"] is None
        await pty.close()

        seen = {}
        monkeypatch.setattr("os.setgid", lambda gid: seen.__setitem__("gid", gid))
        monkeypatch.setattr("os.setuid", lambda uid: seen.__setitem__("uid", uid))
        monkeypatch.setattr("os.setgroups", lambda groups: seen.__setitem__("groups", groups))
        first_preexec()
        assert seen["uid"] == 1234 and seen["gid"] == 5678, seen

    asyncio.run(main())


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX pty backend")
def test_pty_output_survives_exit_before_first_read() -> None:
    """macOS drops unread pty output about a second after a program exits, so a reader
    thread starved on a busy CI runner saw an empty terminal (the flaky failure of
    `test_pty_output_and_exit_code`). The output has to wait for the reader."""
    import time

    from athena.terminal.pty import _Posix

    backend = _Posix(py("print('last words')"), 80, 24, None, None)
    try:
        time.sleep(1.5)  # the program has printed and exited, a starved reader hasn't read
        out = b""
        while (chunk := backend.read()) is not None:
            out += chunk
        assert b"last words" in out
    finally:
        backend.close_fd()


def test_pty_input_and_resize() -> None:
    script = (
        "import os; name = input('name? '); s = os.get_terminal_size(); "
        "print('HI', name.upper(), s.columns, s.lines)"
    )

    async def main() -> str:
        pty = PtySession(py(script), cols=80, rows=24)
        try:
            await drain(pty, until="name?")
            pty.resize(100, 30)
            await pty.write("athena" + ENTER)
            return await drain(pty, until="30")
        finally:
            await pty.close()

    out = asyncio.run(main())
    assert "HI ATHENA 100 30" in out


def test_pty_close_kills_the_program() -> None:
    async def main() -> bool:
        pty = PtySession(py("import time; print('ready', flush=True); time.sleep(60)"))
        await drain(pty, until="ready")
        await pty.close()
        return pty.isalive()

    assert asyncio.run(main()) is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX job control")
def test_ctrl_c_interrupts_like_a_real_terminal() -> None:
    """The shell owns the pty as its controlling terminal, so Ctrl+C reaches the job."""

    async def main() -> tuple[str, int]:
        pty = PtySession(["/bin/sh"])
        try:
            await pty.write("sleep 30" + ENTER)
            await asyncio.sleep(0.5)
            await pty.write("\x03")
            await pty.write("echo after-$((40+2)); exit 7" + ENTER)
            return await drain(pty, timeout=10), await pty.wait()
        finally:
            await pty.close()

    out, code = asyncio.run(main())
    assert "after-42" in out
    assert code == 7


def test_missing_program_exits_127() -> None:
    async def main() -> tuple[str, int]:
        pty = PtySession(["athena-no-such-shell"])
        try:
            return await drain(pty), await pty.wait()
        finally:
            await pty.close()

    if sys.platform == "win32":
        with contextlib.suppress(Exception):  # ConPTY may refuse to spawn it at all
            out, code = asyncio.run(main())
            assert code != 0
        return
    out, code = asyncio.run(main())
    assert code == 127 and "athena-no-such-shell" in out


def test_container_shell_uses_the_runtime_cli() -> None:
    argv = shells.container_shell(Runtime("wsl-docker", ("wsl.exe", "-e", "docker")), "web")
    assert argv[:6] == ["wsl.exe", "-e", "docker", "exec", "-it", "-e"]
    assert argv[7:10] == ["web", "sh", "-c"]
    assert "exec bash" in argv[10]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX login shell")
def test_host_shell_is_a_login_shell() -> None:
    argv = shells.host_shell()
    assert argv[-1] == "-l" and Path(argv[0]).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pty child")
def test_pty_drops_root_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """When drop_to is set, the preexec_fn drops to that user's uid/gid."""
    import asyncio

    from athena.host_user import HostUser

    user = HostUser("alice", 1234, 5678, "alice", Path("/home/alice"), "/bin/bash")
    captured = {}

    class FakeProc:
        pid = 1234

    def fake_popen(
        argv, *, stdin, stdout, stderr, cwd, env, start_new_session, close_fds, preexec_fn=None
    ) -> FakeProc:
        captured["preexec_fn"] = preexec_fn
        return FakeProc()

    monkeypatch.setattr("athena.terminal.pty.subprocess.Popen", fake_popen)

    async def main() -> None:
        PtySession(py("print('dropped')"), drop_to=user)
        assert captured["preexec_fn"] is not None

        calls: list[tuple[str, int]] = []
        monkeypatch.setattr("os.setgid", lambda gid: calls.append(("setgid", gid)))
        monkeypatch.setattr("os.setuid", lambda uid: calls.append(("setuid", uid)))
        captured["preexec_fn"]()
        assert ("setgid", 5678) in calls
        assert ("setuid", 1234) in calls

    asyncio.run(main())


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX users")
def test_pty_does_not_drop_root_without_drop_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """With drop_root=False the child keeps its uid even when Athena runs as root."""
    from athena.terminal import pty as pty_mod

    calls: list[tuple[int, ...]] = []

    monkeypatch.setattr(pty_mod.os, "geteuid", lambda: 0)
    monkeypatch.setattr(pty_mod.os, "setgid", lambda gid: calls.append(("setgid", gid)))
    monkeypatch.setattr(pty_mod.os, "setuid", lambda uid: calls.append(("setuid", uid)))

    backend = pty_mod._Posix(py("print('not dropped')"), 80, 24, None, None, drop_to=None)
    try:
        out = b""
        while (chunk := backend.read()) is not None:
            out += chunk
    finally:
        backend.close_fd()

    assert calls == []
    assert b"not dropped" in out


# ---------------------------------------------------------------- the WebSocket


def manifest_store(*caps: Capability) -> CapabilityStore:
    terminal = Capability(id="terminal.host", label="Terminal", status="ready", provider="pty")
    found = [terminal, *caps] if not any(c.id == "terminal.host" for c in caps) else list(caps)
    manifest = CapabilityManifest(
        os="linux", os_version="test", arch="x86_64", detected_at=datetime.now(UTC),
        capabilities=found,
    )  # fmt: skip
    return CapabilityStore(detector=lambda: manifest)


@pytest.fixture
def client_for(tmp_path: Path):
    with contextlib.ExitStack() as stack:

        def factory(store: CapabilityStore | None = None, shell=None) -> TestClient:
            app = make_app(tmp_path, store=store or manifest_store())
            app.state.terminal_shell = shell or (lambda: py("print(input().upper())"))
            return signed_in(stack.enter_context(TestClient(app)))

        yield factory


def hello(client: TestClient, **extra) -> str:
    return json.dumps(
        {"type": "auth", "csrf": client.headers["X-CSRF-Token"], "cols": 80, "rows": 24, **extra}
    )


def closed_with(ws) -> tuple[int, str]:
    """The server's close code and reason, skipping any output before it."""
    while True:
        message = ws.receive()
        if message["type"] == "websocket.close":
            return message["code"], message.get("reason", "")


def read_until_exit(ws) -> tuple[str, int]:
    out = ""
    while True:
        message = ws.receive()
        if message.get("bytes"):
            out += message["bytes"].decode("utf-8", "replace")
        elif message.get("text"):
            event = json.loads(message["text"])
            if event["type"] == "exit":
                return out, event["code"]
        elif message["type"] == "websocket.close":
            raise AssertionError(f"closed before exit: {message}")


def audit_rows(client: TestClient) -> list[tuple]:
    with client.app.state.db.engine.connect() as conn:
        return list(conn.exec_driver_sql("SELECT action, target, detail FROM audit_log"))


def test_host_session_round_trip_is_audited(client_for) -> None:
    client = client_for()
    with client.websocket_connect("/api/terminal/ws?target=host") as ws:
        ws.send_text(hello(client))
        ready = json.loads(ws.receive_text())
        assert ready["type"] == "ready"
        ws.send_text(json.dumps({"type": "resize", "cols": 120, "rows": 40}))
        ws.send_text(json.dumps({"type": "input", "data": "shout" + ENTER}))
        out, code = read_until_exit(ws)
    assert "SHOUT" in out
    assert code == 0
    rows = audit_rows(client)
    assert ("terminal.open", "host", None) in rows
    close = next(r for r in rows if r[0] == "terminal.close")
    assert close[1] == "host" and close[2].startswith("exit 0")


def test_needs_a_session(client_for, tmp_path: Path) -> None:
    client = TestClient(make_app(tmp_path, store=manifest_store()))
    with client.websocket_connect("/api/terminal/ws") as ws:
        assert closed_with(ws) == (4401, "Not signed in")


def test_needs_the_csrf_token_first(client_for) -> None:
    client = client_for()
    with client.websocket_connect("/api/terminal/ws") as ws:
        ws.send_text(hello(client, csrf="wrong"))
        assert closed_with(ws)[0] == 4403
    with client.websocket_connect("/api/terminal/ws") as ws:
        ws.send_text("not json")
        assert closed_with(ws)[0] == 4403
    assert not [r for r in audit_rows(client) if r[0] == "terminal.open"]


def test_admins_only(client_for) -> None:
    client = client_for()
    with client.app.state.db.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE users SET is_admin = 0")
    with client.websocket_connect("/api/terminal/ws") as ws:
        ws.send_text(hello(client))
        assert closed_with(ws) == (4403, "Only admins can open a terminal")


def test_can_be_turned_off(client_for) -> None:
    client = client_for()
    settings = client.get("/api/settings/system").json()
    assert settings["terminal_enabled"] is True
    res = client.put("/api/settings/system", json={"terminal_enabled": False})
    assert res.status_code == 200
    with client.websocket_connect("/api/terminal/ws") as ws:
        ws.send_text(hello(client))
        code, reason = closed_with(ws)
    assert code == 4409 and "turned off" in reason
    assert ("settings.terminal", "off", None) in audit_rows(client)


def test_unsupported_host(client_for) -> None:
    old = Capability(
        id="terminal.host", label="Terminal", status="unsupported",
        detail="Needs Windows 10 1809 or later",
    )  # fmt: skip
    client = client_for(manifest_store(old))
    with client.websocket_connect("/api/terminal/ws") as ws:
        ws.send_text(hello(client))
        assert closed_with(ws) == (4409, "Needs Windows 10 1809 or later")


@pytest.mark.skipif(sys.platform == "win32", reason="no root concept on Windows")
def test_host_terminal_opens_with_recorded_user(client_for, monkeypatch) -> None:
    from athena.host_user import HostUser

    user = HostUser("alice", 1234, 5678, "alice", Path("/home/alice"), "/bin/bash")
    monkeypatch.setattr("athena.host_user.resolve_host_user", lambda: user)
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("os.setuid", lambda uid: None)
    monkeypatch.setattr("os.setgid", lambda gid: None)
    client = client_for()
    with client.websocket_connect("/api/terminal/ws") as ws:
        ws.send_text(hello(client))
        assert json.loads(ws.receive_text())["type"] == "ready"
        ws.send_text(json.dumps({"type": "input", "data": "whoami" + ENTER}))
        _out, code = read_until_exit(ws)
    assert code == 0
    rows = audit_rows(client)
    assert ("terminal.open", "host", None) in rows


@pytest.mark.skipif(sys.platform == "win32", reason="no root concept on Windows")
def test_host_terminal_refuses_without_recorded_user(client_for, monkeypatch) -> None:
    monkeypatch.setattr("athena.host_user.resolve_host_user", lambda: None)
    monkeypatch.setattr("os.geteuid", lambda: 0)
    client = client_for()
    with client.websocket_connect("/api/terminal/ws") as ws:
        ws.send_text(hello(client))
        code, reason = closed_with(ws)
    assert code == 4409
    assert "recorded" in reason.lower() or "installing user" in reason.lower()
    assert not [r for r in audit_rows(client) if r[0] == "terminal.open"]


def _terminal_ws() -> type:
    from athena.platform.capabilities import Capability

    class FakeStore:
        async def get(self) -> CapabilityManifest:
            manifest = CapabilityManifest(
                os="linux",
                os_version="test",
                arch="x86_64",
                detected_at=datetime.now(UTC),
                capabilities=[
                    Capability(id="terminal.host", label="Terminal", status="ready", provider="pty")
                ],
            )
            return manifest

    class FakeWS:
        class State:
            capabilities = FakeStore()

            def terminal_shell(self=None):
                return py("print(input().upper())")

        app = type("A", (), {"state": State()})()

    return FakeWS


@pytest.mark.skipif(sys.platform == "win32", reason="no root concept on Windows")
def test_plan_drops_root_when_root(client_for, monkeypatch) -> None:
    from athena.host_user import HostUser

    user = HostUser("alice", 1234, 5678, "alice", Path("/home/alice"), "/bin/bash")
    monkeypatch.setattr("athena.host_user.resolve_host_user", lambda: user)
    monkeypatch.setattr("os.geteuid", lambda: 0)
    from athena.api.terminal import Closed, _plan

    plan = asyncio.run(_plan(_terminal_ws(), "host"))
    assert plan.drop_to is user
    monkeypatch.setattr("athena.host_user.resolve_host_user", lambda: None)
    import pytest as _pytest

    with _pytest.raises(Closed):
        asyncio.run(_plan(_terminal_ws(), "host"))


def test_bad_targets(client_for) -> None:
    client = client_for()
    for target, code in [
        ("nope", 4404),
        ("container:-it", 4404),
        ("container:a;b", 4404),
        ("container:web", 4409),  # no container runtime on this host
    ]:
        with client.websocket_connect(f"/api/terminal/ws?target={target}") as ws:
            ws.send_text(hello(client))
            assert closed_with(ws)[0] == code, target


def test_container_shell_goes_through_the_runtime(client_for, monkeypatch) -> None:
    containers = Capability(id="containers", label="Containers", status="ready",
                            provider="wsl-docker")  # fmt: skip
    monkeypatch.setattr(
        terminal_api.shells,
        "container_shell",
        lambda runtime, ref: py(f"print({' '.join([*runtime.cli, ref])!r})"),
    )
    client = client_for(manifest_store(containers))
    with client.websocket_connect("/api/terminal/ws?target=container:web-1") as ws:
        ws.send_text(hello(client))
        assert json.loads(ws.receive_text())["type"] == "ready"
        out, code = read_until_exit(ws)
    assert "wsl.exe -e docker web-1" in out and code == 0
    assert ("terminal.open", "container:web-1", None) in audit_rows(client)


def test_signing_out_closes_open_terminals(client_for) -> None:
    client = client_for(shell=lambda: py("import time; time.sleep(60)"))
    client.app.state.terminal_session_check = 0.1
    with client.websocket_connect("/api/terminal/ws") as ws:
        ws.send_text(hello(client))
        assert json.loads(ws.receive_text())["type"] == "ready"
        assert client.post("/api/auth/logout").status_code == 204
        assert closed_with(ws) == (4401, "Signed out")
    assert len(client.app.state.terminal_sessions) == 0


def test_turning_it_off_closes_open_terminals(client_for) -> None:
    client = client_for(shell=lambda: py("import time; time.sleep(60)"))
    with client.websocket_connect("/api/terminal/ws") as ws:
        ws.send_text(hello(client))
        assert json.loads(ws.receive_text())["type"] == "ready"
        assert client.put("/api/settings/system", json={"terminal_enabled": False}).is_success
        assert closed_with(ws) == (4409, "The terminal was turned off in Settings")
    close = next(r for r in audit_rows(client) if r[0] == "terminal.close")
    assert close[2].startswith("The terminal was turned off")


def test_session_limit(client_for, monkeypatch) -> None:
    monkeypatch.setattr(terminal_api, "MAX_SESSIONS", 0)
    client = client_for()
    with client.websocket_connect("/api/terminal/ws") as ws:
        ws.send_text(hello(client))
        assert closed_with(ws)[0] == 4429


def test_system_settings_need_an_admin(client_for) -> None:
    client = client_for()
    with client.app.state.db.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE users SET is_admin = 0")
    assert client.put("/api/settings/system", json={"terminal_enabled": False}).status_code == 403


_CONSOLE_CHILD = """
import gc, json, subprocess, sys, time

if sys.argv[2] == "raw":  # pywinpty alone
    from winpty import PtyProcess
    from athena.terminal.pty import _Windows

    class Raw(_Windows):
        def __init__(self, argv):
            self.proc = PtyProcess.spawn(argv, dimensions=(24, 80))
            self.pid = self.proc.pid

    pty = Raw(["powershell.exe", "-NoLogo"])
else:
    from athena.terminal.pty import _Windows

    pty = _Windows(["powershell.exe", "-NoLogo"], 80, 24, None, None)
time.sleep(2)
pty.read()
pty.terminate()  # as the terminal WebSocket does when the page closes
del pty
gc.collect()
time.sleep(2)
try:
    r = subprocess.run(["cmd", "/c", "echo", "after"], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, check=True)
    seen = r.stdout.decode().strip()
except OSError as exc:
    seen = f"winerror {getattr(exc, 'winerror', None)}"
with open(sys.argv[1], "w") as f:
    json.dump(seen, f)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="ConPTY console handling")
@pytest.mark.parametrize(("mode", "want"), [("raw", "winerror 6"), ("athena", "after")])
def test_child_processes_still_start_after_a_terminal_session(tmp_path, mode, want):
    """Run like the logon task: pythonw.exe with no console and NULL standard handles.
    One ConPTY session, then a program started the way python-on-whales starts `docker`
    (stdin inherited).

    `raw` (pywinpty alone) shows the bug: its console is freed with the session and the
    standard handles it set are left dead. `athena` keeps a hidden console first.
    python.exe doesn't reproduce it; it gets standard handles even when detached.
    """
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    assert pythonw.is_file()
    script = tmp_path / "child.py"
    script.write_text(_CONSOLE_CHILD)
    result = tmp_path / "result.json"
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESTDHANDLES
    info.hStdInput = info.hStdOutput = info.hStdError = 0
    detached = 0x00000008  # DETACHED_PROCESS: no console
    proc = subprocess.Popen(
        [str(pythonw), str(script), str(result), mode], startupinfo=info, creationflags=detached
    )
    assert proc.wait(timeout=90) == 0
    assert json.loads(result.read_text()) == want
