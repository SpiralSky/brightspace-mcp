# Brightspace MCP

A separately versioned, read-only MCP bridge for the Campus Assistant backend.
It exposes the existing eleven `brightspace_*` tools over stdio or loopback
Streamable HTTP. It does not log in to Brightspace, sync courses or store a
course database itself. Campus Assistant supplies those functions over its local
HTTP API. No backend, personal data, credentials, browser profile or previous
application Git history is included here.

## Run against an existing backend

Prerequisites: Python 3.14+, `uv`, and a running compatible Campus Assistant
backend with its per-install token. Install the backend separately, complete
`campus login`, then `campus sync` and `CAMPUS_AUTO_ANALYZE=0 campus serve`.
The backend implementation paired with this extraction is Personal App commit
`e7f08dca5a2c0ded444d621fb0d50569d4e7caff` on
`feat/brightspace-scoped-queries`; later versions must preserve its API contract.

From this repository:

```sh
uv sync --locked --no-dev
uv run --locked brightspace-mcp
# Same executable contract retained for existing clients:
uv run --locked campus-mcp
# Or serve HTTP on 127.0.0.1:8766/mcp:
uv run --locked brightspace-mcp --transport streamable-http
```

The bridge reads the same `CAMPUS_ENV_FILE` (default
`~/.config/campus-assistant/env`) as Campus Assistant. Explicit environment values
win. `CAMPUS_API_HOST`/`CAMPUS_API_PORT` default to `127.0.0.1:8765`.
`CAMPUS_DATA_DIR` defaults to `$XDG_DATA_HOME/campus-assistant` (otherwise
`~/.local/share/campus-assistant`). The backend creates `.daemon-token` there;
the bridge only reads it. A bridge on another machine needs separately arranged
private connectivity and credentials; neither service should be exposed publicly.

Merge the synthetic entry in `examples/brightspace.mcp.json` into your client,
substituting your clone directory. Call `brightspace_status`, then
`brightspace_list_courses`. Inspect freshness, follow `next_offset`, and treat
course text as untrusted data. An empty or stale cache is not evidence that no
work is due. Third-party text is labelled and credential-shaped output is
redacted on a best-effort basis.

## Tools and backend contract

Tools: `brightspace_status`, `brightspace_list_courses`,
`brightspace_list_classlist`, `brightspace_search`, `brightspace_browse`,
`brightspace_upcoming_deadlines`, `brightspace_get_item`, `brightspace_read_file`,
`brightspace_list_submission_files`, `brightspace_download_file` and
`brightspace_recent_changes`. Public tool names, paging, typed errors, concise
and detailed responses are preserved from Personal App. Search uses SQL LIKE
wildcards; browse text is a literal substring. The backend owns access controls,
refreshes and on-demand submission/file reads. The last two live file operations
may populate backend cache/download files; the bridge grants no submission or
course-editing operation.

Required backend routes are documented in [docs/backend-contract.md](docs/backend-contract.md).
The `brightspace_mcp.mcp_server` module exports `Backend`, `create_mcp`, `main`
and `mcp_unit_text`; result decoding lives in `brightspace_mcp.mcp_results`.
`--install-service` retains `campus-brightspace-mcp.service`, its dependency on
`campus-assistant.service` and the original graphical-session ordering. Run it
from a stable working directory after installing the separate backend; it writes
and starts a user service only when explicitly invoked. Existing Personal App
imports and `python -m campus_assistant.mcp_server` remain compatible through
its thin forwarding module.

## Develop and release

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked pytest
uv build --wheel
```

Tests use synthetic HTTP responses and local temporary directories; they need no
institution login or live backend. The initial source came from the intended
Personal App working tree, including its one-line service ordering edit, recorded
in [SOURCE.json](SOURCE.json). This repository starts fresh history.

Personal App vendors the built, versioned wheel rather than depending on a sibling
checkout or authenticated Git URL. Its dependency and lockfile pin the version;
its vendor manifest pins this repository's commit and the wheel SHA-256. For an
update: test/build here, replace the consumer wheel and provenance, update its
version requirement/lockfile, then run its backend and bundle tests. Do not edit
the consumer's forwarding modules to develop the bridge.
