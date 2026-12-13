"""Command-line setup, sync and MCP entry point."""

import argparse
import asyncio
import getpass
import json
import os
import re
import sqlite3
import subprocess
import sys
import warnings
from pathlib import Path

from . import load_campus_env
from .client import Client
from .config import Config
from .mcp_results import MCPFailure
from .sessions import (
    LOGIN,
    SLUG,
    Settings,
    browser_cookies,
    parse_cookies,
    read_cookie_file,
)
from .standalone import Standalone


def select_backend(mode=None, backend_url=None, url=None, source="default"):
    from .mcp_server import Backend

    if mode == "standalone" and backend_url:
        raise ValueError("--backend-url requires bridge mode.")
    if mode == "bridge" or backend_url:
        load_campus_env()
        return Backend(backend_url or Config().base_url)
    settings = Settings(url, source)
    if mode != "standalone" and not settings.hosts and os.environ.get("CAMPUS_API_HOST"):
        load_campus_env()
        return Backend(Config().base_url)
    return Standalone(settings)


def source_options(parser, *, subcommand=False):
    default = argparse.SUPPRESS if subcommand else None
    parser.add_argument("--url", default=default, help="Brightspace HTTPS origin")
    parser.add_argument("--source", default=default, help="Named Brightspace source slug")


def login(settings, slug, args, *, interactive=False):
    url = settings.hosts.get(slug)
    if not url:
        raise ValueError(LOGIN)
    try:
        if args.browser:
            cookies = browser_cookies(url)
        else:
            if args.cookies_file:
                raw = read_cookie_file(args.cookies_file)
            elif not interactive and os.environ.get("BRIGHTSPACE_COOKIES"):
                raw = os.environ["BRIGHTSPACE_COOKIES"]
            elif not interactive and not sys.stdin.isatty():
                raw = sys.stdin.read()
            else:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    raw = getpass.getpass("Paste a Cookie header or single-line session JSON: ", stream=sys.stderr)
            cookies = parse_cookies(raw, url)
    except (KeyboardInterrupt, EOFError):
        raise ValueError("Sign-in cancelled.") from None
    except getpass.GetPassWarning:
        raise ValueError("This terminal cannot hide session input. Use a private session file.") from None

    async def validate():
        async with Client(url, cookies) as client:
            return await client.whoami()

    try:
        user = asyncio.run(validate())
    except MCPFailure as exc:
        if exc.detail.code == "login_required":
            raise ValueError("Brightspace rejected the session. Complete sign-in and retry login or manual import.") from None
        raise ValueError("Brightspace could not validate the session. Check the origin and connectivity, then retry.") from None
    except KeyboardInterrupt:
        raise ValueError("Sign-in cancelled.") from None
    try:
        settings.save(slug, url, cookies, user)
    except (OSError, ValueError, sqlite3.Error):
        raise ValueError("Could not save the validated Brightspace session to private storage.") from None
    if not interactive:
        print(f"Signed in to brightspace:{slug}. Run brightspace-mcp sync.")


def main(argv=None, *, service_root=None):
    from .mcp_server import create_mcp, mcp_unit_text

    parser = argparse.ArgumentParser(description="Read-only D2L Brightspace MCP server")
    source_options(parser)
    parser.add_argument("--mode", choices=["standalone", "bridge"])
    parser.add_argument("--backend-url", help="Campus-compatible HTTP bridge URL")
    parser.add_argument("--install-service", action="store_true", help="Install the legacy bridge systemd user service")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--port", type=int, default=8766)
    commands = parser.add_subparsers(dest="command")
    sign_in = commands.add_parser("login", help="Validate and save browser session cookies")
    source_options(sign_in, subcommand=True)
    auth = sign_in.add_mutually_exclusive_group()
    auth.add_argument("--cookies-file", type=Path)
    auth.add_argument("--browser", action="store_true", help="Open Chromium for manual sign-in")
    for command in ("sync", "status"):
        source_options(commands.add_parser(command), subcommand=True)
    setup = commands.add_parser("setup", help="Sign in, sync one source and print MCP client configuration")
    source_options(setup, subcommand=True)
    setup.add_argument("--client", choices=["claude", "cursor", "hermes"], default="claude")
    args = parser.parse_args(argv)
    if args.source and not re.fullmatch(SLUG, args.source):
        parser.error("--source must be a lowercase slug containing letters, digits or hyphens.")
    slug = args.source or "default"
    try:
        if args.install_service:
            if args.command or args.mode == "standalone" or args.backend_url or args.url:
                parser.error("--install-service installs the configured legacy bridge user service.")
            unit = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
            unit = unit / "systemd/user/campus-brightspace-mcp.service"
            unit.parent.mkdir(parents=True, exist_ok=True)
            unit.write_text(mcp_unit_text(sys.executable, service_root or Path.cwd(), args.port))
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
            subprocess.run(["systemctl", "--user", "enable", unit.name], check=True)
            subprocess.run(["systemctl", "--user", "restart", unit.name], check=True)
            print(f"Brightspace MCP is listening on loopback port {args.port}.")
        elif args.command:
            if args.mode == "bridge" or args.backend_url:
                parser.error("login, sync, status and setup are standalone commands.")
            settings = Settings(args.url, slug)
            if args.command == "setup":
                from .setup import run_setup

                exit_code = run_setup(settings, slug, args.client, login, Standalone)
                if exit_code:
                    raise SystemExit(exit_code)
                return
            if args.command == "login":
                login(settings, slug, args)
                return
            backend = Standalone(settings)
            source = f"brightspace:{slug}" if args.source or args.url else "brightspace"
            status = asyncio.run(backend.sync(source)) if args.command == "sync" else backend.status(source)
            print(json.dumps(status, indent=2))
            if args.command == "sync":
                selected = [status["sources"][f"brightspace:{key}"] for key in backend.slugs(source)]
                if not selected or any(s["auth_state"] != "ok" or s["errors"] for s in selected):
                    raise SystemExit(1)
        else:
            backend = select_backend(args.mode, args.backend_url, args.url, slug)
            server = create_mcp(backend, port=args.port)
            from .stdio import run_stdio, uses_posix_pipes

            if args.transport == "stdio" and uses_posix_pipes():
                asyncio.run(run_stdio(server._mcp_server))
            else:
                server.run(transport=args.transport)
    except (ValueError, EOFError, OSError, MCPFailure) as exc:
        parser.exit(1, f"brightspace-mcp: {exc}\n")
