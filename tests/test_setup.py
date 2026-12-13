import json
import os
import sys
from types import SimpleNamespace

import httpx
import pytest

from brightspace_mcp import cli, setup
from brightspace_mcp.client import Client
from brightspace_mcp.standalone import Standalone

URL = "https://lms.example.invalid"


@pytest.fixture
def local_setup(tmp_path, monkeypatch, capsys):
    state = SimpleNamespace(reject=False, partial=False, requests=[], tty=True)
    data = tmp_path / "private data"
    monkeypatch.setenv("BRIGHTSPACE_DATA_DIR", str(data))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("BRIGHTSPACE_HOSTS", '{"demo":"https://overridden.example.invalid"}')
    monkeypatch.delenv("BRIGHTSPACE_URL", raising=False)
    monkeypatch.setenv("BRIGHTSPACE_COOKIES", "unused=fixture")
    monkeypatch.setenv("BRIGHTSPACE_COOKIE_SOURCE", "demo")
    monkeypatch.setattr(setup, "interactive_terminal", lambda: state.tty)
    monkeypatch.setattr("builtins.input", lambda: "manual")
    monkeypatch.setattr(cli.getpass, "getpass", lambda *args, **kwargs: "session=fixture")

    def serve(request):
        state.requests.append(request.url.path)
        assert str(request.url).startswith(URL + "/")
        assert request.headers["cookie"] == "session=fixture"
        path = request.url.path
        if path.endswith("/users/whoami"):
            return httpx.Response(401 if state.reject else 200, json={"Identifier": "100"})
        if path.endswith("/myenrollments/"):
            return httpx.Response(200, json={"Items": [{"OrgUnit": {"Id": 42, "Name": "Example"}}]})
        if path.endswith("/news/") and state.partial:
            return httpx.Response(403)
        if path.endswith("/toc"):
            return httpx.Response(200, json={"Modules": []})
        if path.endswith("/myEvents/"):
            return httpx.Response(200, json={"Objects": []})
        assert path.endswith(("/folders/", "/quizzes/", "/myGradeValues/", "/classlist/", "/news/"))
        return httpx.Response(200, json=[])

    transport = httpx.MockTransport(serve)
    monkeypatch.setattr(cli, "Client", lambda *args: Client(*args, transport=transport))
    monkeypatch.setattr(cli, "Standalone", lambda settings, **kwargs: Standalone(settings, transport, **kwargs))
    launcher = tmp_path / ("brightspace-mcp.exe" if os.name == "nt" else "brightspace-mcp")
    launcher = launcher.parent / "path with spaces" / launcher.name
    launcher.parent.mkdir()
    launcher.touch(mode=0o700)
    monkeypatch.setattr(sys, "argv", [str(launcher)])
    state.data, state.launcher = data, launcher
    return state


def test_setup_configuration_and_sync(local_setup, capsys):
    cli.main(["--url", URL, "setup", "--client", "cursor", "--source", "demo"])
    out, err = capsys.readouterr()
    config = json.loads(out)["mcpServers"]["brightspace"]
    assert config == {"command": str(local_setup.launcher), "args": [
        "--mode", "standalone", "--url", URL, "--source", "demo"],
        "env": {"BRIGHTSPACE_DATA_DIR": str(local_setup.data), "BRIGHTSPACE_COOKIES": ""}}
    assert "Signed in and synced brightspace:demo" in err
    assert "brightspace_list_courses" in err and "session=fixture" not in out + err
    assert (local_setup.data / "sessions.json").exists()


def test_setup_reports_partial_and_failed_login_then_recovers(local_setup, capsys):
    args = ["setup", "--url", URL, "--source", "demo", "--client", "hermes"]
    local_setup.partial = True
    with pytest.raises(SystemExit) as partial:
        cli.main(args)
    assert partial.value.code == 1
    out, err = capsys.readouterr()
    assert "sync is incomplete" in err and "announcement" in err
    assert out.startswith("mcp_servers:\n") and json.dumps(str(local_setup.launcher)) in out
    old = (local_setup.data / "sessions.json").read_bytes()
    local_setup.reject = True
    with pytest.raises(SystemExit) as failed:
        cli.main(args)
    assert failed.value.code == 2
    out, err = capsys.readouterr()
    assert out == "" and "Authentication failed" in err
    assert (local_setup.data / "sessions.json").read_bytes() == old
    local_setup.reject = local_setup.partial = False
    cli.main(args)
    assert "Signed in and synced" in capsys.readouterr().err


@pytest.mark.parametrize("mode, message", [
    ("bridge", "standalone commands"),
    ("terminal", "interactive terminal"),
    ("origin", "HTTPS origins"),
    ("cancel", "Setup cancelled"),
])
def test_setup_rejects_unusable_inputs(local_setup, mode, message, monkeypatch, capsys):
    args = ["setup", "--url", URL, "--source", "demo"]
    if mode == "bridge":
        args[0:0] = ["--mode", "bridge"]
    if mode == "terminal":
        local_setup.tty = False
    if mode == "origin":
        args[2] = "http://lms.example.invalid"
    if mode == "cancel":
        monkeypatch.setattr("builtins.input", lambda: "cancel")
    with pytest.raises(SystemExit):
        cli.main(args)
    out, err = capsys.readouterr()
    assert out == "" and message in err
    assert not local_setup.requests and not (local_setup.data / "sessions.json").exists()


def test_absolute_uvx_fallback_and_missing_launcher(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["pytest"])
    monkeypatch.setattr(setup.sysconfig, "get_path", lambda _key: str(tmp_path / "empty"))
    uvx = str(tmp_path / "directory with spaces" / "uvx")
    monkeypatch.setattr(setup.shutil, "which", lambda name: uvx if name == "uvx" else None)
    assert setup.launch_command() == {"command": uvx, "args": ["--from", setup.PACKAGE, "brightspace-mcp"]}
    monkeypatch.setattr(setup.shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="uvx"):
        setup.launch_command()


def test_uv_cache_launch_uses_stable_uvx(tmp_path, monkeypatch):
    cache = tmp_path / "tool cache"
    launcher = cache / ("brightspace-mcp.exe" if os.name == "nt" else "brightspace-mcp")
    cache.mkdir()
    launcher.touch(mode=0o700)
    uvx = str(tmp_path / "stable" / "uvx")
    monkeypatch.setenv("UV_CACHE_DIR", str(cache))
    monkeypatch.setattr(sys, "argv", [str(launcher)])
    monkeypatch.setattr(setup.sysconfig, "get_path", lambda _: str(cache))
    monkeypatch.setattr(setup.shutil, "which", lambda name: uvx if name == "uvx" else str(launcher))
    assert setup.launch_command()["command"] == uvx
