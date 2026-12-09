# Brightspace MCP

Read your D2L Brightspace courses from an MCP client. The server keeps a local
SQLite cache of course content, announcements, deadlines, grades and visible
classlists. It can also retrieve your own submitted files and course attachments
on demand.

## Quickstart

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/getting-started/installation/),
an existing Brightspace account and your institution's Brightspace HTTPS origin.
Run these commands on the machine where your MCP client starts local servers.

```sh
uvx --from git+https://github.com/SpiralSky/brightspace-mcp brightspace-mcp login --url https://lms.example.edu
uvx --from git+https://github.com/SpiralSky/brightspace-mcp brightspace-mcp sync
uvx --from git+https://github.com/SpiralSky/brightspace-mcp brightspace-mcp status
```

Sign into Brightspace in your browser first. At the hidden prompt, paste the
`Cookie` request header from a request to your Brightspace origin, or a single
line of browser-cookie JSON. You can also pass `--cookies-file /path/to/export`
for Playwright storage-state JSON, a browser-exported cookie array, a Netscape
cookie jar or a text file containing a Cookie header. Keep cookie exports private.
A successful login validates the session via Brightspace before saving it.

From a checkout, use `uv run brightspace-mcp login …` and
`uv run brightspace-mcp sync`. To sign in interactively with Chromium from a
checkout, run:

```sh
uv run --extra browser playwright install chromium
uv run --extra browser brightspace-mcp login --browser --url https://lms.example.edu
```

Complete sign-in and any MFA in Chromium, then return to the terminal and press
Enter. Cookie-based access depends on the institution's Brightspace configuration.
Some installations require registered OAuth clients for REST routes or restrict
particular collections by role. Check `status` for per-source errors. See the [D2L authentication documentation](https://docs.valence.desire2learn.com/basic/oauth2.html). For an
expired session, run `login` again and restart the MCP server. A partial `sync` exits with status 1 and
keeps prior snapshots for failed collections.

## Connect an MCP client

For Claude Desktop, merge this entry into `claude_desktop_config.json`.
For Cursor, use the same JSON in `~/.cursor/mcp.json` or `.cursor/mcp.json`.

```json
{
  "mcpServers": {
    "brightspace": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/SpiralSky/brightspace-mcp", "brightspace-mcp"]
    }
  }
}
```

For Hermes Agent, add this entry to `~/.hermes/config.yaml`:

```yaml
mcp_servers:
  brightspace:
    command: uvx
    args:
      - --from
      - git+https://github.com/SpiralSky/brightspace-mcp
      - brightspace-mcp
```

Use the absolute path to `uvx` if your desktop client cannot find it. Restart
the client after editing its configuration and try `brightspace_list_courses`.
StdIO is the default. For local HTTP, run with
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
`brightspace-mcp sync --source demo` for an immediate refresh. Status reports
the last observation for each collection. A denied or unavailable collection can
leave results incomplete, including deadline searches.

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
