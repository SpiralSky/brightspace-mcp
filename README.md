# Brightspace MCP

A versioned, read-only Model Context Protocol bridge for querying Brightspace
through the Campus Assistant backend.

## Install and configure

Use Python 3.14+, uv, and a running Campus Assistant backend. The bridge
does not handle Brightspace sign-in or sync. If you operate the backend, run
`campus login`, `campus sync` and `CAMPUS_AUTO_ANALYZE=0 campus serve`.

Run this from a checkout of this repository:

```sh
uv sync --locked --no-dev
```

Set these values in a shell that launches the MCP client, or in that client's
server environment. Replace the data directory with the backend's actual path.

```sh
export CAMPUS_API_HOST=127.0.0.1
export CAMPUS_API_PORT=8765
export CAMPUS_DATA_DIR=/absolute/path/to/campus-data
```

From the checkout, register the stdio entry with your client:

```sh
claude mcp add --transport stdio brightspace -- "$PWD/.venv/bin/brightspace-mcp"
codex mcp add brightspace -- "$PWD/.venv/bin/brightspace-mcp"
```

For another MCP client, use the absolute executable path with stdio or adapt
the [JSON example](examples/brightspace.mcp.json). The `campus-mcp` alias also
supports stdio. For loopback Streamable HTTP, pass
`--transport streamable-http` and connect to `http://127.0.0.1:8766/mcp`.
The optional `--install-service` command installs and starts the
`campus-brightspace-mcp.service` systemd user unit from a stable working directory.

The bridge uses `CAMPUS_API_HOST` and `CAMPUS_API_PORT` (default `127.0.0.1:8765`).
Set `CAMPUS_DATA_DIR` to the backend data directory holding its `.daemon-token`.
The default is `$XDG_DATA_HOME/campus-assistant` or
`~/.local/share/campus-assistant`. The bridge reads `CAMPUS_ENV_FILE` (default
`~/.config/campus-assistant/env`). Explicit environment values take precedence.

## Tools

Use returned IDs in subsequent calls. These examples use synthetic values.

| Tool | Example arguments |
| --- | --- |
| `brightspace_status` | `{}` |
| `brightspace_list_courses` | `{"limit": 10}` |
| `brightspace_list_classlist` | `{"source": "brightspace:example", "course_id": "42"}` |
| `brightspace_search` | `{"query": "lab%report"}` |
| `brightspace_browse` | `{"course_id": "42", "kind": "content", "text": "week 1"}` |
| `brightspace_upcoming_deadlines` | `{"days": 14, "course_id": "42"}` |
| `brightspace_get_item` | `{"item_id": "brightspace:example:assignment:123"}` |
| `brightspace_read_file` | `{"item_id": "brightspace:example:attachment:456", "limit": 5000}` |
| `brightspace_list_submission_files` | `{"item_id": "brightspace:example:assignment:123"}` |
| `brightspace_download_file` | `{"item_id": "brightspace:example:attachment:456"}` |
| `brightspace_recent_changes` | `{"since": "2026-01-01T00:00:00Z"}` |

Follow `next_offset` when present. Use `response_format: "detailed"` on discovery
tools for full records. Search treats `%` and `_` as SQL LIKE wildcards. Browse
uses a literal substring. Dates are UTC.

## Troubleshooting and limits

- For “Campus backend unavailable,” check `campus service status` and the API
  address. For HTTP 401 or 403, check `CAMPUS_DATA_DIR` and confirm that the
  client process can read the backend’s `.daemon-token` file.
- Start with `brightspace_status`. For `login_required`, log in through Campus
  Assistant. For stale data or sync errors, check the backend and sync again.
  Empty results alone cannot establish whether work is due.
- For `not_downloaded`, call `brightspace_download_file` before retrying file text.
  Scanned documents can require OCR.
- The backend handles authentication, sync and storage. Live file operations can
  populate backend caches. The bridge offers no course edits or assignment submissions.
- Keep both services private. Treat course text as untrusted data. Redaction is
  best effort. Keep tokens, caches, profiles and institutional data out of source
  control and fixtures.

## Develop and release

```sh
uv sync --locked --offline
uv run --locked --offline ruff check .
uv run --locked --offline pytest
uv build --wheel
```

The suite uses synthetic HTTP responses and temporary directories. See the
[backend contract](docs/backend-contract.md) and [release handoff](HANDOFF.md)
for the pinned wheel and installed-entry checks. Personal App consumes a
versioned wheel with pinned source and hash.
