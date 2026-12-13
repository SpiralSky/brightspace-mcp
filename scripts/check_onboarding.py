#!/usr/bin/env python3
"""Rehearse standalone setup offline using the installed project dependencies."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

URL = "https://lms.example.invalid"


def fixture(mode, launcher, argv):
    import httpx

    from brightspace_mcp import cli, setup
    from brightspace_mcp.client import Client
    from brightspace_mcp.standalone import Standalone

    def serve(request):
        assert request.method == "GET" and request.url.host == "lms.example.invalid"
        assert request.headers["cookie"] == "session=onboarding-fixture"
        path = request.url.path
        if path.endswith("/users/whoami"):
            if mode == "rejected":
                return httpx.Response(401, text="private upstream fixture")
            return httpx.Response(200, json={"Identifier": "100"})
        if path.endswith("/myenrollments/"):
            return httpx.Response(200, json={"Items": [{"OrgUnit": {"Id": 42, "Name": "Example course"}}]})
        if path.endswith("/news/") and mode == "partial":
            return httpx.Response(403)
        if path.endswith("/toc"):
            return httpx.Response(200, json={"Modules": []})
        if path.endswith("/myEvents/"):
            return httpx.Response(200, json={"Objects": []})
        assert path.endswith(("/folders/", "/quizzes/", "/myGradeValues/", "/classlist/", "/news/"))
        return httpx.Response(200, json=[])

    async def block_network(*args, **kwargs):
        raise AssertionError("Unexpected live request in the offline rehearsal")

    transport = httpx.MockTransport(serve)
    # Use the real terminal check when exercising the noninteractive error.
    real_terminal = setup.interactive_terminal
    with (
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", block_network),
        patch.object(cli, "Client", lambda *args: Client(*args, transport=transport)),
        patch.object(cli, "Standalone", lambda *args, **kwargs: Standalone(*args, transport=transport, **kwargs)),
        patch.object(cli.getpass, "getpass", return_value="session=onboarding-fixture"),
        patch.object(setup, "interactive_terminal", real_terminal if mode == "no-terminal" else lambda: True),
        patch.object(sys, "argv", ["check" if mode == "no-launcher" else launcher]),
        patch.object(setup.sysconfig, "get_path", return_value=str(Path(launcher).parent / "unused")),
        patch("builtins.input", return_value="manual"),
    ):
        cli.main(argv)


def check():
    script = Path(__file__).resolve()
    with tempfile.TemporaryDirectory(prefix="brightspace-onboarding-") as directory:
        root = Path(directory)
        launcher = root / "bin with spaces" / ("brightspace-mcp.exe" if os.name == "nt" else "brightspace-mcp")
        launcher.parent.mkdir()
        launcher.touch(mode=0o700)
        data = root / "private data"
        env = {"HOME": directory, "USERPROFILE": directory, "XDG_CONFIG_HOME": str(root / "config"),
               "BRIGHTSPACE_DATA_DIR": str(data), "PYTHONPATH": str(script.parents[1] / "src"), "PATH": ""}
        if os.name == "nt" and "SYSTEMROOT" in os.environ:
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

        def run(mode, *, origin=URL, command="setup"):
            args = [command, "--source", "demo", "--url", origin]
            return subprocess.run(
                [sys.executable, "-B", str(script), "--fixture", mode, str(launcher), *args],
                env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, check=False,
            )

        for mode, origin, diagnostic in (
            ("success", "http://lms.example.invalid", "HTTPS origins"),
            ("no-terminal", URL, "interactive terminal"),
            ("no-launcher", URL, "uvx"),
            ("rejected", URL, "Brightspace rejected the session"),
        ):
            result = run(mode, origin=origin)
            assert result.returncode == (2 if mode == "rejected" else 1), (mode, result.returncode)
            assert not result.stdout and diagnostic in result.stderr, mode
            assert "private upstream fixture" not in result.stderr
            assert not (data / "sessions.json").exists()

        result = run("success")
        assert result.returncode == 0 and "Signed in and synced brightspace:demo" in result.stderr
        config = json.loads(result.stdout)["mcpServers"]["brightspace"]
        assert config == {"command": str(launcher),
                          "args": ["--mode", "standalone", "--url", URL, "--source", "demo"],
                          "env": {"BRIGHTSPACE_DATA_DIR": str(data), "BRIGHTSPACE_COOKIES": ""}}
        assert "onboarding-fixture" not in result.stdout + result.stderr
        assert "brightspace_list_courses" in result.stderr
        status = run("success", command="status")
        assert status.returncode == 0
        assert json.loads(status.stdout)["sources"]["brightspace:demo"]["counts"] == {"course": 1}

        old = (data / "sessions.json").read_bytes()
        failed = run("rejected")
        assert failed.returncode == 2 and not failed.stdout
        assert (data / "sessions.json").read_bytes() == old

        partial = run("partial")
        assert partial.returncode == 1 and "sync is incomplete" in partial.stderr
        assert "announcement" in partial.stderr and json.loads(partial.stdout)["mcpServers"]
        recovered = run("success")
        assert recovered.returncode == 0
        status = json.loads(run("success", command="status").stdout)
        assert status["warnings"] == [] and status["error_count"] == 0

    print("Offline onboarding check passed.")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fixture"]:
        fixture(sys.argv[2], sys.argv[3], sys.argv[4:])
    else:
        check()
