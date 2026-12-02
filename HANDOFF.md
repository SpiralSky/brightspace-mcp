# Brightspace MCP bootstrap handoff

The private `SpiralSky/brightspace-mcp` repository supplies the standalone
read-only bridge. Personal App supplies the Campus backend and consumes the
versioned wheel.

For current delivery status, run `steward report brightspace-mcp` in Steward.

| Release input | Value |
| --- | --- |
| Bridge version | `0.1.0` |
| Wheel source commit | `13e045acfd795d7997243e8ea922bc35465cb485` |
| Wheel | `brightspace_mcp-0.1.0-py3-none-any.whl` |
| Wheel SHA-256 | `7c6804553a64f1b95bf4b9b63d80b0264c2ea965694b485ea83e2437a8164f74` |
| Baseline Campus backend | Personal App `e7f08dca5a2c0ded444d621fb0d50569d4e7caff` on `feat/brightspace-scoped-queries` |

## Build, test and install

Use Python 3.14 and uv. From the pinned bridge source checkout, run:

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked pytest
uv build --wheel
sha256sum dist/brightspace_mcp-0.1.0-py3-none-any.whl
```

Compare the hash with the release input above before installing. To install the
wheel with the bridge's locked runtime dependencies in a dedicated environment,
set `BRIDGE_ENV` to an absolute environment path and run from the pinned source
checkout:

```sh
UV_PROJECT_ENVIRONMENT="$BRIDGE_ENV" uv sync --python 3.14 --locked --no-dev --no-install-project
uv pip install --python "$BRIDGE_ENV/bin/python" --no-deps dist/brightspace_mcp-0.1.0-py3-none-any.whl
uv pip check --python "$BRIDGE_ENV/bin/python"
```

Point the MCP client at the installed `brightspace-mcp` executable or its
compatible alias `campus-mcp` under the environment's `bin` directory. Both
default to stdio and can be started from outside the source checkout. For
ordinary use, provide a compatible running Campus backend and its per-install
token via the configuration described in [README.md](README.md).

## Verification on 2026-11-30

- The reused wheel matched the pinned SHA-256. An isolated, non-editable install
  with cached locked runtime dependencies passed `uv pip check`. Python
  3.14.10 loaded bridge version `0.1.0` from the isolated site-packages.
- `uv run --locked --offline ruff check .` passed.
  `uv run --locked --offline pytest` passed all 16 tests.
  uv 0.13.8 warned that its version was outside the declared `uv_build` range
  while preparing the development environment. The smoke used the verified
  wheel from the earlier build.
- On the coordinator's headless host, both aliases from the pinned
  non-editable wheel initialized over stdio, listed 11 tools including
  `brightspace_status`, and called that tool successfully. A synthetic HTTP
  backend on ephemeral TCP loopback required a throwaway bearer token and
  returned HTTP 200 for `GET /brightspace/status`. The smoke asserted that
  the MCP result was successful and its JSON text matched the fixture.
- The managed test environment failed with EPERM on TCP socket creation and
  on the Unix socketpair send used by asyncio to wake the event loop.
  Run the installed stdio smoke on a headless host that permits both.

## Release gates

To reproduce the host smoke, use the pinned wheel and locked environment, a
temporary home and data directory, and a synthetic Campus HTTP server on an
ephemeral `127.0.0.1` port. Configure `CAMPUS_API_PORT` and a throwaway
`.daemon-token`. For each alias, initialize over stdio, list the tools and
call `brightspace_status`. Verify the authenticated GET and expected MCP
response.

The Personal App coordinator accepted the local release bundle from commit
`f56b7938f328a6e8a30a8eec4325755649da684b`. The archive
`brightspace-mcp-0.1.0.zip` has SHA-256
`1ffed4f03a41b6d36fb64a6f95872b317a99ee4dc28d7b66daca151e5c2b236c`
and contains the pinned `brightspace_mcp-0.1.0-py3-none-any.whl` with the wheel
SHA-256 listed above. A clean extraction installed successfully with
`uv sync --locked --no-dev --offline`. All three installed stdio entries
(`campus-mcp`, `brightspace-mcp` and `python -m campus_assistant.mcp_server`)
initialized, listed 11 tools and returned synthetic status and course results
via an authenticated disposable Campus HTTP backend on loopback. Acceptance
covers the local bundle and synthetic backend checks. Publication and live
Campus or institutional verification remain outside this acceptance.
