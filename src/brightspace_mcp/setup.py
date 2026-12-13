"""Interactive standalone onboarding and copyable MCP client configuration."""

import argparse
import asyncio
import json
import os
import shutil
import sys
import sysconfig
from pathlib import Path

from .sessions import private_dir

PACKAGE = "git+https://github.com/SpiralSky/brightspace-mcp"


def launch_command():
    """Find an absolute launcher that can run outside this terminal's PATH."""
    executable = Path("brightspace-mcp.exe" if os.name == "nt" else "brightspace-mcp")
    current = Path(sys.argv[0]).absolute()
    scripts = Path(sysconfig.get_path("scripts")) / executable
    found = shutil.which("brightspace-mcp")
    cache_root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "uv"
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        cache_root = Path(os.environ["LOCALAPPDATA"]) / "uv" / "cache"
    cache = Path(os.environ.get("UV_CACHE_DIR") or cache_root).resolve()
    candidates = [current, scripts, Path(found).absolute() if found else None]
    for path in candidates:
        # uvx can run the entry point from an evictable tool environment.
        if (path and path.name == executable.name and path.is_file() and os.access(path, os.X_OK)
                and not path.resolve().is_relative_to(cache)):
            return {"command": str(path), "args": []}
    if path := shutil.which("uvx"):
        return {"command": str(Path(path).absolute()), "args": ["--from", PACKAGE, "brightspace-mcp"]}
    raise ValueError("Install brightspace-mcp or make uvx available in this terminal before running setup.")


def client_config(client, launch):
    if client != "hermes":
        return json.dumps({"mcpServers": {"brightspace": launch}}, indent=2)
    lines = ["mcp_servers:", "  brightspace:", f'    command: {json.dumps(launch["command"])}', "    args:"]
    lines.extend(f"      - {json.dumps(arg)}" for arg in launch["args"])
    if launch.get("env"):
        lines.append("    env:")
        lines.extend(f"      {key}: {json.dumps(value)}" for key, value in launch["env"].items())
    return "\n".join(lines)


def prompt(message):
    print(message, file=sys.stderr, end="", flush=True)
    try:
        return input().strip()
    except (KeyboardInterrupt, EOFError):
        raise ValueError("Setup cancelled.") from None


def interactive_terminal():
    return sys.stdin.isatty() and sys.stderr.isatty()


def standalone_launch(settings, slug):
    launch = launch_command()
    launch["args"] += ["--mode", "standalone", "--url", settings.hosts[slug], "--source", slug]
    # Use the saved session that setup validated, even if the client inherits a legacy override.
    launch["env"] = {"BRIGHTSPACE_DATA_DIR": str(settings.data), "BRIGHTSPACE_COOKIES": ""}
    return launch


def run_setup(settings, slug, client, login, backend_factory):
    if not interactive_terminal():
        raise ValueError("Setup requires an interactive terminal. Use login and sync for manual setup.")
    url = settings.hosts.get(slug)
    if not url:
        raise ValueError("Set a Brightspace HTTPS origin with setup --url or configure the selected source first.")
    launch = standalone_launch(settings, slug)
    private_dir(settings.data)
    print(f"Set up brightspace:{slug} at {url}.", file=sys.stderr)
    choice = prompt("Choose browser, manual, or file authentication (or cancel): ").lower()
    if choice in ("", "cancel"):
        raise ValueError("Setup cancelled.")
    if choice not in ("browser", "manual", "file"):
        raise ValueError("Choose browser, manual, or file authentication.")
    file = None
    if choice == "file":
        path = prompt("Path to the private session file: ")
        if not path:
            raise ValueError("Setup cancelled.")
        file = Path(path).expanduser()
    try:
        login(settings, slug, argparse.Namespace(browser=choice == "browser", cookies_file=file), interactive=True)
    except ValueError as exc:
        print(f"Authentication failed. {exc}", file=sys.stderr)
        return 2

    async def sync_source():
        backend = backend_factory(settings, use_env_cookies=False)
        source = f"brightspace:{slug}"
        status = await backend.sync(source)
        return status["sources"][source], await backend.freshness(source=source, active_only=True)

    status, readiness = asyncio.run(sync_source())
    recovery = f"Run brightspace-mcp sync --source {slug}, then check brightspace-mcp status --source {slug}."
    if status["auth_state"] == "login_required":
        print(f"Authentication failed during sync. Run brightspace-mcp login --source {slug}, then sync and restart the MCP server.",
              file=sys.stderr)
        return 2
    partial = bool(status["errors"] or readiness["coverage"]["state"] != "complete")
    if partial:
        print(f"Signed in, but sync is incomplete. {recovery}", file=sys.stderr)
        for error in (status["errors"] or readiness["errors"])[:3]:
            print(error[:200], file=sys.stderr)
    else:
        print(f"Signed in and synced brightspace:{slug}.", file=sys.stderr)
    print(f"Copy the configuration into your client, restart it, then call brightspace_list_courses with source brightspace:{slug}.",
          file=sys.stderr)
    print(client_config(client, launch))
    return int(partial)
