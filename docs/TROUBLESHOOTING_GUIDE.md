# Troubleshooting Guide

This guide is organized by what you see: the message the tool printed, or the behavior you did not expect. Each entry gives the cause and what to do. Start with the three checks in the first section; between them they find most problems.

- [Start Here](#start-here)
- [Starting a Session](#starting-a-session)
- [Finding a Session](#finding-a-session)
- [Stopping a Session](#stopping-a-session)
- [Traffic and Capture](#traffic-and-capture)
- [Tunnels and Certificates](#tunnels-and-certificates)
- [Watchdog](#watchdog)
- [After a Reboot](#after-a-reboot)
- [Session Files and `apply`](#session-files-and-apply)
- [Interactive Menu](#interactive-menu)
- [Installation and Environment](#installation-and-environment)
- [Scripts](#scripts)
- [Reading the Logs](#reading-the-logs)
- [Getting Help](#getting-help)

---

## Start Here

**1. Check the environment.**

```bash
socat-manager doctor
```

One screen: socat and what it was built with, whether its traffic dump works, openssl, the port tools, tcpdump and capture permission, IPv6, the state directory and its permissions, the recorded sessions, and the watchdog supervisor. A `[✗]` line names a feature that will not work on this machine; a `[!]` line names a limitation. It changes nothing.

**2. Check which state directory you are looking at.**

```bash
socat-manager status -v
```

The last lines print the state directory in use and the socat listeners the system reports. Each account has its own state directory, and `SOCAT_MANAGER_BASE` overrides it. A session started with `sudo`, by another account, or with a different `SOCAT_MANAGER_BASE` is not in your list. A large share of "it is not there" and "it did not stop" reports come down to this.

**3. Read what the session itself said.**

```bash
socat-manager status <SID>               # state, process tree, port, command, log files
cat logs/session-<SID>-error.log         # what socat wrote to standard error
cat logs/session-<SID>.log               # launch, restarts, stop
socat-manager audit --session <SID>      # the recorded events, even after the session is gone
```

`<SID>` is the 8-character session ID. `logs/` is in the state directory printed in step 2. When socat refuses to start or ends early, its own reason is in the error log. A session started with `--capture` has no error log: socat's standard error is the capture log, so look there.

---

## Starting a Session

### "socat not found in PATH -- cannot launch session"

socat is not installed, or not on the `PATH` of the account running the command (a service account or `sudo` may have a shorter `PATH`).

```bash
sudo apt-get install -y socat        # Debian, Ubuntu
sudo dnf install -y socat            # Rocky, Alma, RHEL
sudo pacman -S socat                 # Arch
command -v socat
```

### "Port N (proto) is already in use"

Something is listening on that port under that protocol and, when `--bind` was given, on that address.

```bash
socat-manager status -v              # this tool's sessions, and what the system reports
ss -t -l -n -p | grep :<PORT>        # TCP; use -u for UDP
```

- If it is a session of this tool, stop it: `socat-manager stop --port <PORT>`.
- If `status` does not list it but `ss` shows a socat process, it belongs to another account's state directory (see Start Here, step 2) or was started outside this tool.
- If it is another service, choose another port, or bind a different address with `--bind`.

### "Session ... failed -- process N died immediately: ..."

socat started and exited within the first moments. The text after the last colon is socat's own reason; the same text is in `logs/session-<SID>-error.log`. Common reasons:

| socat reports | Cause |
|---------------|-------|
| `bind(...): Address already in use` | The port was taken between the check and the launch, or by a socket the check could not see |
| `bind(...): Cannot assign requested address` | `--bind` names an address this host does not have |
| `bind(...): Permission denied` | A port below 1024 without root |
| `unknown option` | An option given with `--socat-opts`, or a feature this socat build lacks (`doctor` lists them) |
| A certificate or key error | See [Tunnels and Certificates](#tunnels-and-certificates) |

### "Port N is privileged (<1024); root/sudo required"

A warning printed before the launch when the port is below 1024 and the command is not running as root. The launch then fails with `Permission denied`. Run the command with `sudo`, and use `sudo` for `status` and `stop` on that session too, because the session is then root's. To bind low ports without root, the socat binary can be given the capability (`sudo setcap cap_net_bind_service=+ep /usr/bin/socat`); every user who can run socat then has it.

### "Cannot start '...': this host has no IPv6 support"

The session needs an IPv6 listener (`tcp6`, `udp6`) and the host has none. Use `tcp4` or `udp4`, or enable IPv6 on the host. `doctor` shows the state on its "IPv6 on this host" line.

### "Maximum session count (256) reached"

256 sessions are recorded. Records of sessions that are no longer running count until they are removed:

```bash
socat-manager status                 # how many are DEAD or STALE
socat-manager restore --dry-run      # if they should come back, restore them instead
socat-manager status --cleanup       # remove the records of sessions that are not running
```

### "Neither ss nor netstat available; cannot check port"

Without a socket listing tool the port check is skipped and the launch proceeds; a busy port then shows up as "died immediately" (above). Install iproute2 (`ss`).

### `batch` exits 1

At least one listener did not start. The summary's "Not started" lines name each one and the reason, and `--json` lists them under `not_started`. The listeners that did start are running; nothing is rolled back.

### "--dual-stack was requested and the ... session did not start" (exit status 1)

`--dual-stack` asks for two sessions and the second, the twin, is not running. The usual reason is its port being taken under the other transport ("already in use -- skipping dual-stack"); for a tunnel bound to an IPv6 address it is that the UDP forwarder is IPv4. The first session did start, is named in the message, and keeps running: nothing is rolled back. Free the port and start the missing protocol on its own with `--proto`, or stop the first session and run the command again. With `--json` the twin is listed under `not_started`.

### "session directory lock not acquired within 10s"

Another `socat-manager` command of the same account held the session lock for the whole wait. Run the command again. If it persists, look for a hung command: `pgrep -af socat-manager`.

---

## Finding a Session

### A session I started is not in `status`

In order of likelihood:

1. **A different state directory.** It was started with `sudo`, by another account, from another source tree, or with `SOCAT_MANAGER_BASE` set. Run `status -v` the same way you started it.
2. **It was stopped or given up.** `socat-manager audit --history` lists every session with its end time and final state (`stopped`, `crashed`, `watchdog_exhausted`).
3. **Its record was cleaned up** by `status --cleanup` after its process ended.

### "Session '...' not found" (exit status 3)

The target matched no session ID, name, or port in this state directory. `socat-manager status` lists what is recorded. A name must match exactly.

### `DEAD`

Nothing is running under the recorded PID or process group: the process failed, was killed outside the tool, or the machine restarted and the PID is unused. Read `logs/session-<SID>-error.log` for why. Then relaunch it (`socat-manager restore`) or remove the record (`socat-manager status --cleanup`).

### `STALE`

The recorded PID exists but belongs to a different process: the machine was rebooted, or the PID was reused after the session ended. The session is not running, and the tool will not signal the unrelated process. `restore` relaunches the session; `status --cleanup` or `stop <SID>` removes the record without signalling anything.

### `ALIVE`, but nothing connects

The process is running; the problem is reachability. Check, in order: the bind address in `status <SID>` (a session bound to `127.0.0.1` is reachable only from the host itself), an `--allow` range that excludes the client, a firewall, and for a relay whether the remote target accepts connections. With `--capture`, a refused connection to the remote target appears in the capture log as a line beginning `E connect(`.

---

## Stopping a Session

### Sessions keep running after Ctrl+C or after the terminal closes

By design. Each session runs in its own process group, detached from the command that started it. Stop sessions with `stop`:

```bash
socat-manager stop <SID>
socat-manager stop --all
```

### "Session ... still alive after grace period, sending SIGKILL..."

The session's processes did not exit within 5 seconds of SIGTERM, usually because a connection handler was busy. The stop then forces them and completes. Nothing needs doing.

### "Port N (proto) may still be in TIME_WAIT state" or "may not be fully stopped -- manual verification recommended"

After the processes were ended the port still appeared in use. For TCP this is normally the kernel holding the port briefly; check again after a few seconds:

```bash
ss -t -l -n -p | grep :<PORT>
```

If a process still holds the port and it is not one this tool started, the tool leaves it alone.

### "Session ... is stale: PID ... now belongs to a different process"

The record's PID is no longer the session's process. `stop` removes the record and signals nothing. See `STALE` above.

### "not signaling ... -- the recorded process is gone and that number now belongs to something else"

Part of the session (the socat process, the packet capture, or the supervisor) could not be verified as the one this session started, so it was not signalled. The rest of the stop proceeds. This is the safeguard working, typically after a reboot.

### "Other socat processes are running on this host"

Printed after `stop --all` when socat processes remain that this state directory did not start: another account's sessions, or socat run by hand. They were left alone. Stop them from the account that owns them.

### "Specify what to stop" (exit status 2)

`stop` needs exactly one selector: a session ID, `--all`, `--name`, `--port`, `--pid`, or `-f FILE`.

### `stop --port` stopped more than I wanted

`--port` stops every session on that port, of every protocol. To stop one protocol of a dual-stack pair, stop it by session ID.

---

## Traffic and Capture

### The capture log is empty, or contains only "exiting on signal 15"

That line is socat's own message when the session is stopped. socat writes the dump only for bytes it relays, so an empty log means no data passed.

1. Confirm a client reached the session: the right address (`--bind` limits where the listener exists) and port.
2. For `forward`, `redirect`, and `tunnel`, confirm the remote end accepted the connection. A refusal is logged in the capture log as `E connect(...)`.
3. Confirm the session was started with `--capture`: the command in `status <SID>` contains `-v`. Capture cannot be added to a running session.
4. Confirm the dump works on this host: the "socat: traffic dump (-v)" line of `doctor`.
5. Confirm you are reading the log in the right state directory.

### Wireshark cannot open the capture log

A `--capture` log is socat's text dump, not a packet capture. Use `--pcap` for a file Wireshark opens. The two can be combined.

### "--pcap requested but tcpdump is not installed" / "--pcap: tcpdump exited immediately"

The session started; only the packet capture did not. Install tcpdump, and run as root or grant the binary `CAP_NET_RAW`. `doctor` reports both conditions on its tcpdump line.

### The pcap of a tunnel shows only encrypted data

A packet capture records what is on the wire, which for a tunnel's listening side is TLS. The decrypted payload is in the `--capture` log.

### The listener's data log is empty

`logs/listener-<proto>-<port>.log` receives what clients send. If clients connect and send nothing, it stays empty. If you gave `--logfile`, the data is in that file.

---

## Tunnels and Certificates

### "TLS tunnels require TCP. UDP is not supported for encrypted tunnels."

`tunnel` was given a UDP protocol. Use `tcp4` or `tcp6`. With `--dual-stack`, a plaintext UDP forwarder is added beside the TLS listener; it is not encrypted.

### "openssl not found in PATH -- cannot generate certificates"

A certificate was to be generated and openssl is missing. Install openssl, or supply your own pair with `--cert` and `--key`.

### "Certificate not found" / "Key not found"

The path given with `--cert` or `--key` does not exist or is not readable by this account.

### "--cert provided without --key" (or the reverse)

Both are needed. With only one, the tool warns, ignores it, and generates a self-signed pair, which is probably not what you intended. Give both.

### The client refuses the certificate

A generated certificate is self-signed. Give the client the certificate file from `certs/` in the state directory as its trusted CA, connect with verification disabled for a test (`socat - OPENSSL:host:port,verify=0`), or use a certificate from an authority the client already trusts. A client also checks the name: the certificate's common name (`--cn`) must be the name the client connects to.

### The client is rejected when `--cafile` is used

With `--cafile` the tunnel requires a client certificate signed by an authority in that file. A client that presents none, or one signed by another authority, fails the handshake. Test with `socat - OPENSSL:host:port,cert=client.pem,key=client.key,verify=0`.

### An old TLS client cannot connect

Tunnels refuse TLS below 1.2. Update the client.

### The tunnel fails to start on an old socat

If the error log shows socat rejecting an OpenSSL option, the socat build is too old to set a minimum TLS version, or was built without OpenSSL. `doctor` shows the version and the OpenSSL line.

---

## Watchdog

### The watchdog keeps restarting a session

The process ends soon after every start. The session log shows each restart; the error log shows socat's reason.

```bash
cat logs/session-<SID>.log
cat logs/session-<SID>-error.log
```

Usual causes: the port was taken by another process, or a certificate or key file the session needs was removed. A remote target that is down does not cause restarts: the listener stays up and individual connections fail.

### A watched session disappeared

After the limit of consecutive failed restarts (default 10) the watchdog gives the session up and removes its record. `socat-manager audit --history` shows it with the final state `watchdog_exhausted`. Fix the cause and start the session again.

### `status` shows no `WD:` for a session started with `--watchdog`

No supervisor is watching it. The launch logged an error saying the session is running without auto-restart, and `doctor` reports watched sessions without a supervisor. `socat-manager restore` starts the supervisor when watched sessions need one.

### Every watched session shows the same `WD:` PID

Expected. One supervisor process serves all watched sessions of a state directory.

---

## After a Reboot

### All sessions show `DEAD` or `STALE`

Session records survive a reboot; the processes do not.

```bash
socat-manager restore --dry-run
socat-manager restore
```

To have this happen at boot, install the unit described in SETUP_GUIDE.md, "Restoring Sessions at Boot (systemd)". Do not run `status --cleanup` first: it removes the records `restore` needs.

### "cannot be restored: port N (proto) is in use"

Something else took the port. Free it and run `restore` again.

### "cannot be restored: its record holds no usable argument list"

The record was written by a release that did not store the argument list, or the record is damaged. Stop the session (`socat-manager stop <SID>`) and start it again.

### "restore failed: ..."

socat refused to start; the text after the colon is its reason. A certificate that no longer exists and an address not yet configured at boot are the usual ones. SETUP_GUIDE.md has a table of boot-time causes under "When a session does not come back".

### "Watched sessions were restored but no supervisor could be started"

The sessions are running without auto-restart. Run `socat-manager doctor` and read the master log for the supervisor's error.

---

## Session Files and `apply`

### "Session file refused: ..." (exit status 2)

The file was checked before anything was launched, and nothing was started. The message names the entry and the reason: an unknown key, a value of the wrong type, a missing or repeated `name`, a missing required option, or TOML that does not parse. Keys are the command-line options without the leading dashes; `conf/sessions.toml.example` shows every form.

### `apply` started nothing

Every entry was already running under its name. That is the intended result of repeating the command. `--dry-run` shows what it would start.

### `apply` exits 1

One entry failed to launch; the others were started. The error names the entry. Fix it and run `apply` again: only the missing session is started.

---

## Interactive Menu

### Running with no arguments prints usage and exits 2

The implicit menu needs a terminal. Under cron, a service unit, `ssh` without a terminal, or a pipe, there is none. Run a command instead, or `socat-manager menu` if you intend to drive the menu from piped input.

### Ctrl+C does not exit the menu

In the menu, Ctrl+C cancels the current prompt and returns to the previous panel. Choose `0` at the main menu to exit. Sessions keep running after the menu closes.

### No colors

Colors are used only when the output is a terminal. Piped or redirected output is plain.

---

## Installation and Environment

### `socat-manager: command not found`

The command exists only after an install with pip. Either run `python3 socat-manager.py` from the source tree, or install and make sure pip's script directory (usually `~/.local/bin`) is on your `PATH`. Under `sudo` the `PATH` is different: use the absolute path printed by `command -v socat-manager`.

### "socat-manager requires Python 3.12+", or a `SyntaxError` on start

The interpreter is older than 3.12. Check `python3 --version` and run the tool with a newer interpreter, for example `python3.12 socat-manager.py`.

### `ModuleNotFoundError: No module named 'socat_manager'`

The package is not on the import path. Run `python3 socat-manager.py` from the source tree, install with pip, or set `PYTHONPATH=src` when using `python3 -m socat_manager`.

### pip refuses with "externally-managed-environment"

The distribution protects its system Python. Install into a virtual environment, or see SETUP_GUIDE.md, Method 2.

### "Session records from an earlier release remain in ..."

An installed copy of an earlier release kept its state beside the installed script. Those sessions are not visible at the current location. To inspect or stop them, run the command with `SOCAT_MANAGER_BASE` set to the directory the warning names.

### The state directory cannot be created

The command exits 1 and names the path. Check that the account can write there, or point `SOCAT_MANAGER_BASE` at a directory it owns. Under systemd, the directory must be listed in the unit's `ReadWritePaths=`.

---

## Scripts

### Telling outcomes apart

| Exit status | Meaning |
|-------------|---------|
| 0 | Success |
| 1 | The operation, or part of it, failed |
| 2 | Usage error: bad option or value, refused file |
| 3 | The target matched no session |

### Parsing output

Use `--json`. Standard output then carries exactly one JSON document and progress goes to standard error, so `2>/dev/null` leaves clean JSON. Do not parse the human-readable lines: their wording is not a stable interface.

### A command prints a log line before its output

Informational lines go to standard error. Add `-q` to suppress them, or redirect standard error.

---

## Reading the Logs

```bash
# More detail from any command
socat-manager listen --port 8080 --log-level DEBUG

# The newest master log: everything the last invocation logged
ls -t logs/socat-manager-*.log | head -1

# All errors and warnings
grep -h "ERROR\|WARNING\|CRITICAL" logs/socat-manager-*.log | tail -50

# Everything one invocation did, across files, by its correlation ID
grep -rh "corr:<ID>" logs/
```

Each line is `<timestamp> [<LEVEL>] [corr:<ID>] [<component>] <message>`. The correlation ID is the same for every line of one invocation and is stored in the session record as `CORRELATION`, so a session can be traced back to the command that created it. USAGE_GUIDE.md, section 10, lists every log file.

---

## Getting Help

1. Run `socat-manager doctor` and read this guide for the message you see.
2. Read the [FAQ](Frequently_Asked_Questions_(FAQ).md).
3. Open an issue using the bug report form, and include: the output of `socat-manager doctor`, the command you ran, the complete output with `--log-level DEBUG`, and the session's error log. Remove addresses and names you do not want published.
4. For a suspected vulnerability, do not open an issue. Follow SECURITY.md.
