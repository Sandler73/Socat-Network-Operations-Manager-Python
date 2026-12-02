# Configuration Examples

This directory holds example files for the two commands that read a file:
port lists for `socat-manager batch --file`, and a session file for
`socat-manager apply -f`. The tool reads none of these examples by itself; copy
one, edit it, and name it on the command line. In an installed copy, `conf/`
in the state directory is a convenient place to keep your own.

## Port list format

A port list for `batch --file`:

- One port per line.
- Lines beginning with `#` are comments.
- Blank lines are ignored.
- Inline comments are **not** supported -- a port must be alone on its line. A
  line such as `8080  # proxy` is treated as an invalid port and skipped with a
  warning. Put the comment on its own line above the port instead.
- Any line that is not a valid port (1–65535) is skipped with a warning rather
  than aborting the run.
- Ports are deduplicated and sorted before listeners are started, and each port
  becomes an independent session.

## Provided examples

| File | Contents |
|------|----------|
| `ports.conf.example` | A general starting point mixing commented privileged ports and active high ports. |
| `web-services.conf.example` | Common web and application/development server ports. |
| `database-services.conf.example` | Common database service ports (for observing client connection attempts). |
| `high-ports.conf.example` | High and ephemeral-range ports that bind without root. |

## Usage

```bash
# Start listeners for every active port in a file
socat-manager batch --file conf/web-services.conf.example

# Same, on UDP instead of the default tcp4
socat-manager batch --file conf/high-ports.conf.example --proto udp4

# The equivalent inline forms, without a file
socat-manager batch --ports 8080,8081,8443
socat-manager batch --range 10000-10002
```

Ports below 1024 require root or `sudo` to bind. Copy an example to a name of
your choice and edit it; files ending in `.conf` (rather than `.conf.example`)
are ignored by version control so local, deployment-specific lists are not
committed by accident.

## Session files

`sessions.toml.example` is an example for `socat-manager apply -f`: a set of
sessions described in one TOML file, brought up with `apply -f` and taken down
with `stop -f`.

```bash
cp conf/sessions.toml.example conf/sessions.toml
socat-manager apply -f conf/sessions.toml --dry-run    # check the file, show what would start
socat-manager apply -f conf/sessions.toml              # start what is not already running
socat-manager stop  -f conf/sessions.toml              # stop the sessions the file names
```

Each `[[session]]` table is one session. `mode` and `name` are required in
every table; `name` must be unique in the file, because it is how `apply` and
`stop -f` find the session. Every other key is one of the mode's command-line
options without the leading dashes, written with hyphens or underscores
(`max-restarts` and `max_restarts` are the same key).

| Key | Type | `listen` | `forward` | `tunnel` | `redirect` |
|-----|------|:--------:|:---------:|:--------:|:----------:|
| `mode` | string | required | required | required | required |
| `name` | string | required | required | required | required |
| `port` | number | required | | required | |
| `lport` | number | | required | | required |
| `rhost` | string | | required | required | required |
| `rport` | number | | required | required | required |
| `proto` | string | yes | yes | yes | yes |
| `remote-proto` | string | | yes | | |
| `dual-stack` | true/false | yes | yes | yes | yes |
| `bind` | string | yes | yes | yes | yes |
| `allow` | string (CIDR) | yes | yes | yes | yes |
| `tcpwrap` | true, or a name | yes | yes | yes | yes |
| `capture` | true/false | yes | yes | yes | yes |
| `pcap` | true/false | yes | yes | yes | yes |
| `watchdog` | true/false | yes | yes | yes | yes |
| `max-restarts` | number | yes | yes | yes | yes |
| `backoff` | number | yes | yes | yes | yes |
| `logfile` | string | yes | | | |
| `socat-opts` | string | yes | | | |
| `cert`, `key` | string | | | yes | |
| `cn` | string | | | yes | |
| `cafile` | string | | | yes | |
| `regenerate-cert` | true/false | | | yes | |

- `batch` is not a mode in a session file, because a batch has no single
  session to name. List its ports as `listen` entries.
- The options that concern one invocation, not a session (`json`, `verbose`,
  `quiet`, `log-level`, `no-audit`), are not keys; give them on the `apply`
  command line.
- The whole file is checked before anything is launched. An unknown key, a
  value of the wrong type, a missing or repeated `name`, or a missing required
  key refuses the file, names the entry and the reason, and exits 2.
- An entry with `dual-stack = true` also starts a twin named
  `<name>-<protocol>` (for example `intake-udp4`). `stop -f` stops the twin
  with it.
- A file named `sessions.toml` here is ignored by version control, like the
  port lists.

`docs/USAGE_GUIDE.md`, section 5.4, has the full description of `apply`.
