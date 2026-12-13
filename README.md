# Brightspace MCP

Read your D2L Brightspace courses from an MCP client. The server keeps a local
SQLite cache of course content, announcements, deadlines, grades and visible
classlists. It can also retrieve your own submitted files and course attachments
on demand.

## Quickstart

Run setup on the machine where your MCP client starts local servers. You need
an existing Brightspace account, your institution's HTTPS origin, and a terminal
for sign-in. For a local installation or checkout, use Python 3.11 or newer.
Check `python3 --version` before installing. If you use the example launch
command below, check `uvx --version` first. Install the missing prerequisite
before configuring the client. See [uv installation](https://docs.astral.sh/uv/getting-started/installation/).

With an installed executable, run:

```sh
brightspace-mcp setup --url https://lms.example.edu --client claude
```

With uvx, run:

```sh
uvx --from git+https://github.com/SpiralSky/brightspace-mcp brightspace-mcp setup --url https://lms.example.edu
```

Use `--client cursor` for Cursor JSON or `--client hermes` for Hermes YAML.
Setup asks you to choose browser, manual, or private-file authentication. It
validates your session and syncs only the selected source (`default` unless you
pass `--source`). Copy the configuration printed on stdout. Prompts and status
messages go to stderr. Setup leaves client configuration files for you to edit.
The generated launcher uses the saved session and clears any inherited
`BRIGHTSPACE_COOKIES` override.

### Authentication and recovery

Browser sign-in uses the optional `browser` extra, its Chromium binary, and a
graphical desktop. In a checkout with uv, prepare it and launch sign-in with:

```sh
uv run --extra browser playwright install chromium
uv run --extra browser brightspace-mcp login --browser --url https://lms.example.edu
```

You can also run `uv run --extra browser brightspace-mcp setup --url https://lms.example.edu`
and choose `browser`. Complete your institution's SSO and MFA in the isolated
Chromium window, return to Brightspace, then type `yes` in the terminal.

For manual sign-in, use the hidden prompt in setup or run
`brightspace-mcp login --url https://lms.example.edu`. Paste a Cookie request
header for the selected Brightspace origin or single-line session JSON locally.
For file import, select `file` in setup or pass `--cookies-file /path/to/export`
to `login`. Supported formats include Playwright storage-state JSON,
browser-exported cookie arrays, Netscape cookie jars and Cookie header text.
Use a private regular file (mode `0600` on POSIX). Keep session data out of
client configuration and chat.

If authentication fails, retry login with a current session. If you signed in
but setup reports incomplete sync, use `brightspace-mcp status --source demo`
to inspect errors and `brightspace-mcp sync --source demo` to retry, substituting
your source slug. Setup exits with 0 on success, 1 for incomplete sync, and 2
when authentication fails. Standalone `sync` still exits with 1 for partial
sync and retains prior snapshots for failed collections. For an expired session,
log in again, sync the affected source, and restart the MCP server. If the
institution denies an API route, that collection may remain incomplete. See
[D2L authentication documentation](https://docs.valence.desire2learn.com/basic/oauth2.html).

## Connect an MCP client

For Claude Desktop, merge setup's JSON entry into `claude_desktop_config.json`.
For Cursor, merge it into `~/.cursor/mcp.json` or `.cursor/mcp.json`. For Hermes
Agent, merge setup's YAML entry into `~/.hermes/config.yaml`.

The [example JSON](examples/brightspace.mcp.json) uses an absolute `uvx` path
placeholder. Replace it with the output of `command -v uvx` (or
`(Get-Command uvx).Source` in PowerShell). Keep the executable and each argument
separate, including when paths contain spaces. An installed Brightspace
executable can be used directly by setting `command` to its absolute path and
`args` to `["--mode", "standalone"]`. If you use a custom data directory, keep
the same `BRIGHTSPACE_DATA_DIR` in the client environment that you used during
login and sync.

Restart the client and call `brightspace_list_courses`. Use the returned
`source` and `course_id` with `brightspace_upcoming_deadlines`, and pass
`next_offset` as `offset` to continue a paginated query with the same filters.
Stdio is the default. For local HTTP, run with
`--transport streamable-http --port 8766` and connect to
`http://127.0.0.1:8766/mcp`. Keep the HTTP endpoint private to your machine.

## Configuration and sync

A successful login remembers the host. Use `login --source demo --url …` for
another host or account. In tools, `brightspace` queries all configured sources
and `brightspace:demo` selects that named source. For course-scoped queries,
pass the source and course ID returned by `brightspace_list_courses`.

You can supply `--url`, set `BRIGHTSPACE_URL` for the default host, or define
named hosts via `BRIGHTSPACE_HOSTS` as a JSON map. The optional
`$XDG_CONFIG_HOME/brightspace-mcp/config.json` (default `~/.config`) uses
`{"hosts":{"demo":"https://lms.example.edu"}}`. CLI URL overrides take precedence
over environment, config and remembered hosts. `BRIGHTSPACE_COOKIES` accepts
the same formats as cookie import and applies to the default host unless
`BRIGHTSPACE_COOKIE_SOURCE` names another slug. Treat this environment variable
as a secret and keep it out of shared MCP configuration.

Discovery tools sync on demand when the cache is missing or six hours old. Use
`brightspace-mcp sync --source demo` for an immediate refresh. List results report
freshness for the selected source, course and collection. An empty result with
`coverage.empty_result: incomplete` may reflect missing, stale, denied or
interrupted collection refreshes. `coverage.empty_result: no_matches` means the
covered query returned zero matches. Check `brightspace_status` for the full
collection observations.

## Tools

| Tool | Use |
| --- | --- |
| `brightspace_status` | Inspect login, freshness, sync errors and item counts |
| `brightspace_list_courses` | Discover courses and their source and course IDs |
| `brightspace_list_classlist` | List visible course members and permitted fields |
| `brightspace_search` | Search titles and bodies |
| `brightspace_browse` | Filter cached items by source, course, kind and literal text |
| `brightspace_upcoming_deadlines` | List dated work and events with an optional overdue window |
| `brightspace_get_item` | Read an item, its metadata and attachment IDs |
| `brightspace_read_file` | Read paginated text from a downloaded text or HTML file |
| `brightspace_list_submission_files` | List your uploaded files across assignment attempts |
| `brightspace_download_file` | Save an attachment, content file or upload locally |
| `brightspace_recent_changes` | List cache changes since an ISO 8601 timestamp with timezone |

The download limit is 25 MiB per file. Plain text and HTML extraction reads up
to 2 MiB. Open other formats, including PDF and Office documents, using their
downloaded originals. Times are UTC. Use `next_offset` to continue paginated
results.

## Data and permissions

Standalone requests to Brightspace use GET over HTTPS and stay on the configured
origin. The server has no Brightspace submission, editing or deletion tools.
It keeps browser-session cookies in a `0600` `sessions.json` and stores course
data and downloads below the same private data directory
(`$XDG_DATA_HOME/brightspace-mcp`, default `~/.local/share/brightspace-mcp`, or
`BRIGHTSPACE_DATA_DIR`). It does not store passwords. Tool output labels course
and document content as untrusted and applies best-effort credential redaction.
Your MCP client can receive course data, classlist fields and local download paths.

## Optional HTTP bridge

For an existing Campus Assistant backend, start the MCP server with
`--mode bridge` or `--backend-url http://127.0.0.1:8765`.
`CAMPUS_API_HOST` selects bridge mode when no standalone hosts are configured.
The bridge uses `CAMPUS_DATA_DIR/.daemon-token` (or the Campus default data
directory) and the existing [backend contract](docs/backend-contract.md).
Use the Campus backend to manage its sign-in and sync. Standalone setup is for
the local Brightspace cache.
