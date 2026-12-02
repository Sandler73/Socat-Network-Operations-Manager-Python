#!/usr/bin/env python3
# ==============================================================================
# FILE        : .github/scripts/e2e.py
# ==============================================================================
# Synopsis    : End-to-end check of socat-manager against a real socat
# Description : Runs the tool the way an operator does, as a separate process
#               given on the command line, and checks what it does on the
#               machine: ports that accept connections, bytes that arrive,
#               processes that are restarted, records that are removed. The
#               unit tests replace the launch with a mock; this script is the
#               part of the gate that does not.
#
#               Scenarios, each independent:
#                 doctor        the environment check passes
#                 listen        a listener accepts, records what it receives,
#                               and releases the port when stopped
#                 forward       bytes sent to the local port come back from
#                               the remote end
#                 tunnel        a TLS client is relayed; TLS below 1.2 is
#                               refused; the generated key is private
#                 watchdog      a killed session is restarted under the same
#                               session ID; stopping it ends the supervisor
#                 restore       a session whose process is gone is relaunched
#                               with the same session ID
#                 apply         a session file is brought up, applied again
#                               without change, and taken down
#                 batch         a port held by another process is reported,
#                               the others start, and the command exits 1
#                 statuses      usage error 2, no match 3
#                 completion    the bash script is valid bash
#                 json          every --json document is the only thing on
#                               standard output
#
# Notes       : - The command under test is whatever follows `--`. It is run
#                 with SOCAT_MANAGER_BASE set to a new temporary directory, so
#                 the run touches no existing state.
#               - Every listener binds 127.0.0.1 on a port the kernel assigns.
#               - Cleanup runs whatever happens: `stop --all` in the temporary
#                 state directory, then the directory is removed.
#               - Standard library only. Needs socat; the tunnel scenario also
#                 needs openssl. A missing tool fails the run unless
#                 --allow-missing is given, in which case the scenario is
#                 reported as skipped.
#
# Execution   : python3 .github/scripts/e2e.py [--only NAME]... [--allow-missing]
#                                       [--keep] -- COMMAND [ARG]...
#                 --only NAME      run only the named scenario; repeatable
#                 --allow-missing  skip scenarios whose tools are absent
#                 --keep           leave the temporary state directory behind
#
# Examples    : python3 .github/scripts/e2e.py -- socat-manager
#               python3 .github/scripts/e2e.py -- python3 socat-manager.py
#               python3 .github/scripts/e2e.py --only tunnel -- python3 -m socat_manager
#
# Version     : 1.2.4
# ==============================================================================

"""End-to-end check of socat-manager against a real socat."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from collections.abc import Callable
from pathlib import Path

LOOPBACK: str = "127.0.0.1"


class Failed(Exception):
    """A scenario found the tool doing something other than expected."""


class Skipped(Exception):
    """A scenario could not run because a tool it needs is absent."""


def expect(condition: bool, message: str) -> None:
    """Raise Failed with ``message`` unless ``condition`` holds."""
    if not condition:
        raise Failed(message)


def wait_until(predicate: Callable[[], bool], timeout: float, step: float = 0.1) -> bool:
    """Poll ``predicate`` until it is true or ``timeout`` seconds pass."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def free_port() -> int:
    """Return a loopback TCP port the kernel reports as free."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((LOOPBACK, 0))
        return int(probe.getsockname()[1])


def accepts(port: int) -> bool:
    """Report whether something accepts TCP connections on loopback ``port``."""
    try:
        with socket.create_connection((LOOPBACK, port), timeout=1):
            return True
    except OSError:
        return False


def alive(pid: int) -> bool:
    """Report whether ``pid`` is a running process (an exited, uncollected one is not)."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return state.rpartition(")")[2].split()[:1] not in (["Z"], ["X"])


class EchoServer:
    """A TCP server on loopback that sends back what it receives."""

    def __init__(self) -> None:
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind((LOOPBACK, 0))
        self._listener.listen(8)
        self.port: int = int(self._listener.getsockname()[1])
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(connection,), daemon=True).start()

    @staticmethod
    def _echo(connection: socket.socket) -> None:
        with connection:
            while True:
                try:
                    data = connection.recv(4096)
                except OSError:
                    return
                if not data:
                    return
                connection.sendall(data)

    def close(self) -> None:
        self._listener.close()


class Tool:
    """The command under test, run against one temporary state directory."""

    def __init__(self, command: list[str], base: Path) -> None:
        self.command: list[str] = command
        self.base: Path = base
        self.env: dict[str, str] = dict(os.environ, SOCAT_MANAGER_BASE=str(base))
        self.env.pop("SOCAT_MANAGER_AUDIT", None)

    def run(self, *args: str, expect_status: int | None = 0) -> subprocess.CompletedProcess[str]:
        """Run the tool with ``args``; fail unless it exits ``expect_status``."""
        done = subprocess.run(  # noqa: S603 -- the command under test, no shell
            [*self.command, *args], env=self.env, capture_output=True, text=True,
            timeout=120, check=False, stdin=subprocess.DEVNULL,
        )
        if expect_status is not None and done.returncode != expect_status:
            raise Failed(
                f"`{' '.join(args)}` exited {done.returncode}, expected {expect_status}\n"
                f"--- stderr ---\n{done.stderr[-1500:]}"
            )
        return done

    def json(self, *args: str, expect_status: int = 0) -> dict[str, object] | list[object]:
        """Run with --json and return the document, which must be all of stdout."""
        done = self.run(*args, "--json", expect_status=expect_status)
        try:
            return json.loads(done.stdout)  # type: ignore[no-any-return]
        except json.JSONDecodeError as exc:
            raise Failed(
                f"`{' '.join(args)} --json`: standard output is not one JSON document ({exc})\n"
                f"--- stdout ---\n{done.stdout[:600]}"
            ) from exc

    def session_file(self, sid: str) -> Path:
        return self.base / "sessions" / f"{sid}.session"

    def recorded_pid(self, sid: str) -> int:
        """Return the PID the session file records, or 0."""
        try:
            for line in self.session_file(sid).read_text(encoding="utf-8").splitlines():
                if line.startswith("PID="):
                    return int(line[4:])
        except (OSError, ValueError):
            return 0
        return 0

    def session_count(self) -> int:
        return len(list((self.base / "sessions").glob("*.session")))


def started(document: object) -> dict[str, object]:
    """Return the single session a launch document reports."""
    expect(isinstance(document, dict), "the result document is not an object")
    assert isinstance(document, dict)
    sessions = document.get("sessions")
    expect(isinstance(sessions, list) and len(sessions) == 1,
           f"expected one started session, got {sessions!r}")
    assert isinstance(sessions, list)
    return sessions[0]  # type: ignore[no-any-return]


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# ==============================================================================
# SCENARIOS
# ==============================================================================


def scenario_doctor(tool: Tool) -> None:
    document = tool.json("doctor")
    expect(isinstance(document, dict) and document.get("ok") is True,
           f"doctor reported a failure: {document!r}")


def scenario_listen(tool: Tool) -> None:
    port = free_port()
    session = started(tool.json("listen", "--port", str(port), "--bind", LOOPBACK, "--name", "e2e-listen"))
    sid, pid = str(session["session_id"]), int(str(session["pid"]))
    expect(alive(pid), f"the listener process {pid} is not running")
    expect(wait_until(lambda: accepts(port), 5), f"nothing accepts on {LOOPBACK}:{port}")
    expect(session["bind"] == LOOPBACK, "the session does not record its bind address")

    expect(mode_of(tool.base / "sessions") == 0o700, "sessions/ is not mode 0700")
    expect(mode_of(tool.session_file(sid)) == 0o600, "the session file is not mode 0600")

    with socket.create_connection((LOOPBACK, port), timeout=3) as client:
        client.sendall(b"hello-from-e2e\n")
    data_log = tool.base / "logs" / f"listener-tcp4-{port}.log"
    expect(wait_until(lambda: data_log.is_file() and b"hello-from-e2e" in data_log.read_bytes(), 5),
           f"the bytes sent were not recorded in {data_log.name}")
    expect(mode_of(data_log) == 0o600, "the data log is not mode 0600")

    records = tool.json("status", "e2e-listen")
    expect(isinstance(records, list) and len(records) == 1 and records[0]["state"] == "alive",  # type: ignore[index,call-overload]
           f"status does not show the session alive: {records!r}")

    stopped = tool.json("stop", "--name", "e2e-listen")
    assert isinstance(stopped, dict)
    expect([s["session_id"] for s in stopped["stopped"]] == [sid], "stop did not report the session")  # type: ignore[union-attr,index]
    expect(wait_until(lambda: not accepts(port), 5), "the port still accepts after stop")
    expect(not alive(pid), "the listener process survived stop")
    expect(not tool.session_file(sid).exists(), "the session record survived stop")
    tool.run("status", "e2e-listen", expect_status=3)


def scenario_forward(tool: Tool) -> None:
    echo = EchoServer()
    try:
        port = free_port()
        tool.run("forward", "--lport", str(port), "--rhost", LOOPBACK, "--rport", str(echo.port),
                 "--bind", LOOPBACK, "--name", "e2e-forward")
        expect(wait_until(lambda: accepts(port), 5), "the forward does not accept")
        with socket.create_connection((LOOPBACK, port), timeout=3) as client:
            client.sendall(b"ping-through-forward")
            client.settimeout(5)
            expect(client.recv(64) == b"ping-through-forward", "the forward did not relay both ways")
        tool.run("stop", "--name", "e2e-forward")
        expect(wait_until(lambda: not accepts(port), 5), "the forward port still accepts after stop")
    finally:
        echo.close()


def scenario_tunnel(tool: Tool) -> None:
    if shutil.which("openssl") is None:
        raise Skipped("openssl is not installed")
    echo = EchoServer()
    try:
        port = free_port()
        tool.run("tunnel", "--port", str(port), "--rhost", LOOPBACK, "--rport", str(echo.port),
                 "--bind", LOOPBACK, "--name", "e2e-tunnel")
        expect(wait_until(lambda: accepts(port), 8), "the tunnel does not accept")

        keys = list((tool.base / "certs").glob("socat-key-*.pem"))
        expect(len(keys) == 1, f"expected one generated key under the state directory, found {len(keys)}")
        expect(mode_of(keys[0]) == 0o600, "the generated private key is not mode 0600")

        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # the certificate is self-signed by design
        with socket.create_connection((LOOPBACK, port), timeout=5) as raw, \
                context.wrap_socket(raw) as secure:
            expect(secure.version() in ("TLSv1.2", "TLSv1.3"), f"negotiated {secure.version()}")
            secure.sendall(b"ping-through-tls")
            secure.settimeout(5)
            expect(secure.recv(64) == b"ping-through-tls", "the tunnel did not relay both ways")

        old = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        old.check_hostname = False
        old.verify_mode = ssl.CERT_NONE
        try:
            with warnings.catch_warnings():
                # Offering a deprecated protocol on purpose, to see it refused.
                warnings.simplefilter("ignore", DeprecationWarning)
                old.set_ciphers("DEFAULT:@SECLEVEL=0")
                old.minimum_version = ssl.TLSVersion.TLSv1
                old.maximum_version = ssl.TLSVersion.TLSv1_1
        except (ssl.SSLError, ValueError):
            pass  # this Python cannot offer old TLS at all; the next block still must not succeed
        else:
            refused = False
            try:
                with socket.create_connection((LOOPBACK, port), timeout=5) as raw, \
                        old.wrap_socket(raw):
                    pass
            except (ssl.SSLError, OSError):
                refused = True
            expect(refused, "the tunnel accepted a TLS 1.1 client")

        tool.run("stop", "--name", "e2e-tunnel")
        expect(wait_until(lambda: not accepts(port), 5), "the tunnel port still accepts after stop")
    finally:
        echo.close()


def scenario_watchdog(tool: Tool) -> None:
    port = free_port()
    session = started(tool.json("listen", "--port", str(port), "--bind", LOOPBACK,
                                "--name", "e2e-watched", "--watchdog", "--backoff", "1"))
    sid, first = str(session["session_id"]), int(str(session["pid"]))
    expect(session["watched"] is True, "the session is not reported as watched")
    supervisor_id = tool.base / "sessions" / "supervisor.id"
    expect(wait_until(supervisor_id.is_file, 5), "no supervisor was recorded")
    supervisor = int(supervisor_id.read_text(encoding="utf-8").split()[0])
    expect(alive(supervisor), "the supervisor is not running")

    os.kill(first, signal.SIGKILL)
    expect(wait_until(lambda: tool.recorded_pid(sid) not in (0, first) and alive(tool.recorded_pid(sid)), 25),
           "the killed session was not restarted")
    expect(wait_until(lambda: accepts(port), 8), "the restarted session does not accept")
    expect(tool.session_file(sid).exists(), "the restart did not keep the session ID")

    replacement = tool.recorded_pid(sid)
    tool.run("stop", "--name", "e2e-watched")
    expect(wait_until(lambda: not alive(replacement), 8), "the restarted process survived stop")
    time.sleep(2.5)  # longer than one restart delay
    expect(not accepts(port), "the session came back after it was stopped")
    expect(wait_until(lambda: not alive(supervisor), 15),
           "the supervisor kept running with nothing left to watch")


def scenario_restore(tool: Tool) -> None:
    port = free_port()
    session = started(tool.json("listen", "--port", str(port), "--bind", LOOPBACK, "--name", "e2e-restore"))
    sid, first = str(session["session_id"]), int(str(session["pid"]))
    os.kill(first, signal.SIGKILL)
    expect(wait_until(lambda: not alive(first), 5), "the session process did not die")
    expect(wait_until(lambda: not accepts(port), 5), "the port still accepts after the process died")

    preview = tool.run("restore", "--dry-run")
    expect("e2e-restore" in preview.stdout + preview.stderr, "the preview does not name the session")
    expect(not accepts(port), "a dry run started the session")

    restored = started(tool.json("restore"))
    expect(restored["session_id"] == sid, "the restored session has a different session ID")
    expect(restored["bind"] == LOOPBACK, "the restored session lost its bind address")
    expect(wait_until(lambda: accepts(port), 5), "the restored session does not accept")
    tool.run("stop", sid)


def scenario_apply(tool: Tool) -> None:
    first, second = free_port(), free_port()
    plan = tool.base / "e2e-sessions.toml"
    plan.write_text(
        f'[[session]]\nmode = "listen"\nname = "e2e-apply-a"\nport = {first}\nbind = "{LOOPBACK}"\n\n'
        f'[[session]]\nmode = "listen"\nname = "e2e-apply-b"\nport = {second}\nbind = "{LOOPBACK}"\n',
        encoding="utf-8",
    )
    tool.run("apply", "-f", str(plan), "--dry-run")
    expect(not accepts(first), "a dry run started a session")

    tool.run("apply", "-f", str(plan))
    expect(wait_until(lambda: accepts(first) and accepts(second), 6), "apply did not start both sessions")
    before = tool.session_count()
    tool.run("apply", "-f", str(plan))
    expect(tool.session_count() == before, "applying the same file again started more sessions")

    tool.run("stop", "-f", str(plan))
    expect(wait_until(lambda: not accepts(first) and not accepts(second), 6), "stop -f left a session up")
    expect(tool.session_count() == before - 2, "stop -f left session records behind")


def scenario_batch(tool: Tool) -> None:
    first, third = free_port(), free_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind((LOOPBACK, 0))
        holder.listen(1)
        held = int(holder.getsockname()[1])
        document = tool.json("batch", "--ports", f"{first},{held},{third}", "--bind", LOOPBACK,
                             expect_status=1)
    assert isinstance(document, dict)
    running = sorted(int(str(s["local_port"])) for s in document["sessions"])  # type: ignore[union-attr,index]
    missing = [int(str(s["local_port"])) for s in document["not_started"]]  # type: ignore[union-attr,index]
    expect(running == sorted([first, third]), f"sessions lists {running}, expected {sorted([first, third])}")
    expect(missing == [held], f"not_started lists {missing}, expected [{held}]")
    expect(document["ok"] is False and document["exit_status"] == 1, "the document does not report the failure")
    expect(accepts(first) and accepts(third), "the listeners that started are not accepting")
    for session in document["sessions"]:  # type: ignore[union-attr]
        expect(tool.session_file(str(session["session_id"])).is_file(),  # type: ignore[index]
               "a session in the document has no record")
    tool.run("stop", "--port", str(first))
    tool.run("stop", "--port", str(third))


def scenario_statuses(tool: Tool) -> None:
    tool.run("listen", expect_status=2)                       # required option missing
    tool.run("stop", "--name", "e2e-no-such-session", expect_status=3)
    tool.run("status", "e2e-no-such-session", expect_status=3)
    tool.run("status", expect_status=0)
    version = tool.run("--version")
    expect("socat-manager" in version.stdout + version.stderr, "--version does not name the tool")


def scenario_completion(tool: Tool) -> None:
    script = tool.run("completion", "bash").stdout
    expect("_socat_manager" in script and "complete -F" in script, "the bash script is not a completion script")
    if shutil.which("bash"):
        checked = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True,  # noqa: S603, S607
                                 check=False, timeout=30)
        expect(checked.returncode == 0, f"bash rejects the completion script: {checked.stderr.strip()}")
    target = tool.base / "completion" / "socat-manager.bash"
    tool.run("completion", "bash", "--output", str(target))
    expect(target.read_text(encoding="utf-8") == script, "--output wrote a different script")
    tool.run("completion", "bash", "--output", "../outside", expect_status=2)


def scenario_json(tool: Tool) -> None:
    listing = tool.json("status")
    expect(isinstance(listing, list), "status --json is not a JSON array")
    nothing = tool.json("stop", "--name", "e2e-no-such-session", expect_status=3)
    expect(isinstance(nothing, dict) and nothing["exit_status"] == 3, "the no-match document is wrong")
    pruned = tool.json("logs", "prune", "--older-than", "3650", "--dry-run")
    expect(isinstance(pruned, dict) and pruned["removed"] == [], "a ten-year prune preview removed something")


SCENARIOS: dict[str, Callable[[Tool], None]] = {
    "doctor": scenario_doctor,
    "listen": scenario_listen,
    "forward": scenario_forward,
    "tunnel": scenario_tunnel,
    "watchdog": scenario_watchdog,
    "restore": scenario_restore,
    "apply": scenario_apply,
    "batch": scenario_batch,
    "statuses": scenario_statuses,
    "completion": scenario_completion,
    "json": scenario_json,
}

# ==============================================================================
# ENTRY POINT
# ==============================================================================


def main(argv: list[str] | None = None) -> int:
    """Run the scenarios against the command given after ``--``.

    Returns:
        0 when every scenario passed (or was skipped with --allow-missing),
        1 when any failed, 2 on a usage error.
    """
    raw: list[str] = list(sys.argv[1:] if argv is None else argv)
    if "--" not in raw:
        print("usage: e2e.py [--only NAME]... [--allow-missing] [--keep] -- COMMAND [ARG]...",
              file=sys.stderr)
        return 2
    split: int = raw.index("--")
    cli = argparse.ArgumentParser(description="End-to-end check of socat-manager against a real socat.")
    cli.add_argument("--only", action="append", choices=sorted(SCENARIOS), default=None)
    cli.add_argument("--allow-missing", action="store_true")
    cli.add_argument("--keep", action="store_true")
    args = cli.parse_args(raw[:split])
    command: list[str] = raw[split + 1:]
    if not command:
        print("e2e: no command given after --", file=sys.stderr)
        return 2
    if shutil.which("socat") is None:
        print("e2e: socat is not installed", file=sys.stderr)
        return 0 if args.allow_missing else 1

    base: Path = Path(tempfile.mkdtemp(prefix="socat-manager-e2e-"))
    tool = Tool(command, base)
    results: list[tuple[str, str, str]] = []
    try:
        for name in args.only or list(SCENARIOS):
            started_at = time.monotonic()
            try:
                SCENARIOS[name](tool)
                outcome, detail = "PASS", ""
            except Skipped as exc:
                outcome, detail = ("SKIP" if args.allow_missing else "FAIL"), str(exc)
            except Failed as exc:
                outcome, detail = "FAIL", str(exc)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError) as exc:
                outcome, detail = "FAIL", f"{type(exc).__name__}: {exc}"
            print(f"  {outcome}  {name:<11s} {time.monotonic() - started_at:5.1f}s", flush=True)
            if detail:
                print("        " + detail.replace("\n", "\n        "), flush=True)
            results.append((name, outcome, detail))
            if outcome == "FAIL":
                # Leave nothing running for the next scenario to trip over.
                tool.run("stop", "--all", expect_status=None)

        leftover: int = tool.session_count() if (base / "sessions").is_dir() else 0
        if leftover:
            print(f"  FAIL  cleanup     {leftover} session record(s) left after every scenario stopped its own")
            results.append(("cleanup", "FAIL", ""))
    finally:
        try:
            tool.run("stop", "--all", expect_status=None)
        except (OSError, subprocess.SubprocessError):
            pass
        if args.keep:
            print(f"  state directory kept: {base}")
        else:
            shutil.rmtree(base, ignore_errors=True)

    failed: int = sum(1 for _name, outcome, _detail in results if outcome == "FAIL")
    passed: int = sum(1 for _name, outcome, _detail in results if outcome == "PASS")
    skipped: int = sum(1 for _name, outcome, _detail in results if outcome == "SKIP")
    print(f"e2e: {passed} passed, {failed} failed, {skipped} skipped  ({' '.join(command)})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
