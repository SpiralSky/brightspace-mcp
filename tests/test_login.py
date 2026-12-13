import os
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest

from brightspace_mcp import cli, sessions
from brightspace_mcp.client import Client
from brightspace_mcp.standalone import Standalone

URL = "https://lms.example.invalid"
FOREIGN = "https://sso.example.invalid"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("BRIGHTSPACE_DATA_DIR", str(tmp_path / "private data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for key in ("BRIGHTSPACE_URL", "BRIGHTSPACE_HOSTS", "BRIGHTSPACE_COOKIES", "BRIGHTSPACE_COOKIE_SOURCE"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def chromium(monkeypatch):
    class Error(Exception):
        pass

    state = SimpleNamespace(events=[], destination=URL + "/d2l/home", confirmation="yes", fault=None)

    def goto(url, *, wait_until):
        assert url == URL and wait_until == "domcontentloaded"
        state.events.append("open")
        if state.fault == "navigation":
            raise Error("private navigation diagnostic")

    def cookies(urls):
        assert urls == [URL, URL + "/d2l/api/", URL + "/d2l/home"]
        state.events.append("cookies")
        return [{"name": "sid", "value": "fixture", "domain": "lms.example.invalid"},
                {"name": "foreign", "value": "foreign-fixture", "domain": "sso.example.invalid"}]

    def launch(*, headless):
        assert headless is False
        if state.fault == "missing":
            raise Error("Executable doesn't exist at /private/path")

        def title():
            # Only a protocol call delivers navigation queued during input().
            page.url = state.destination
            return "Fixture"

        page = SimpleNamespace(goto=goto, url=state.destination, title=title)
        context = SimpleNamespace(
            new_page=lambda: page,
            cookies=cookies, close=lambda: state.events.append("context closed"))
        return SimpleNamespace(new_context=lambda: context, close=lambda: state.events.append("browser closed"))

    @contextmanager
    def playwright():
        try:
            yield SimpleNamespace(chromium=SimpleNamespace(launch=launch))
        finally:
            state.events.append("playwright closed")

    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(Error=Error, sync_playwright=playwright))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda: state.confirmation)
    monkeypatch.setenv("DISPLAY", ":fixture")
    return state


@pytest.mark.parametrize("failure,expected", [
    ("missing", "Chromium is missing"),
    ("headless", "graphical desktop"),
    ("cancelled", "cancelled"),
    ("interrupt", "cancelled"),
    ("foreign", "selected Brightspace origin"),
    ("navigation", "could not finish"),
])
def test_browser_error_and_cleanup(chromium, failure, expected, monkeypatch, capsys):
    chromium.fault = failure
    if failure == "cancelled":
        chromium.confirmation = ""
    if failure == "interrupt":
        def interrupt():
            raise KeyboardInterrupt
        monkeypatch.setattr("builtins.input", interrupt)
    if failure == "foreign":
        chromium.destination = FOREIGN
    if failure == "headless":
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.delenv("DISPLAY")
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(ValueError, match=expected) as caught:
        sessions.browser_cookies(URL)
    assert "private" not in str(caught.value)
    assert "cookies" not in chromium.events
    if failure not in ("headless", "missing"):
        assert chromium.events[-3:] == ["context closed", "browser closed", "playwright closed"]
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("returning", [True, False])
def test_navigation_during_confirmation(chromium, monkeypatch, returning):
    home = URL + "/d2l/home"
    chromium.destination = FOREIGN if returning else home

    def confirm():
        chromium.destination = home if returning else FOREIGN
        return "yes"

    monkeypatch.setattr("builtins.input", confirm)
    if returning:
        assert sessions.browser_cookies(URL)
        assert "cookies" in chromium.events
    else:
        with pytest.raises(ValueError, match="selected Brightspace origin"):
            sessions.browser_cookies(URL)
        assert "cookies" not in chromium.events


def test_private_manual_import_and_browser_account_change(chromium, tmp_path, monkeypatch, capsys):
    settings = sessions.Settings(URL)
    settings.save("default", URL, sessions.parse_cookies("old=fixture", URL), "100")
    old = settings.path.read_bytes()
    options = SimpleNamespace(browser=True, cookies_file=None)
    seen = []

    def whoami(request):
        assert request.url.host == "lms.example.invalid"
        assert request.url.path == "/d2l/api/lp/1.43/users/whoami"
        assert request.headers["cookie"] == "sid=fixture"
        assert chromium.events[-3:] == ["context closed", "browser closed", "playwright closed"]
        seen.append(request.url)
        if len(seen) == 1:
            return httpx.Response(401, text="private upstream payload")
        return httpx.Response(200, json={"Identifier": "101"})

    transport = httpx.MockTransport(whoami)
    monkeypatch.setattr(cli, "Client", lambda *args: Client(*args, transport=transport))
    with pytest.raises(ValueError, match="rejected"):
        cli.login(settings, "default", options)
    assert settings.path.read_bytes() == old

    def failed_replace(*args):
        raise OSError("private storage diagnostic")

    with monkeypatch.context() as patch:
        patch.setattr(sessions.Path, "replace", failed_replace)
        with pytest.raises(ValueError, match="Could not save"):
            cli.login(settings, "default", options)
    assert settings.path.read_bytes() == old
    assert {path.name for path in settings.data.iterdir()} == {"sessions.json", "sessions.lock.db"}

    before = Standalone(settings).scope("default")
    cli.login(settings, "default", options)
    assert Standalone(sessions.Settings()).scope("default") != before
    assert sessions.Settings().session("default")["user"] == "101"
    assert "fixture" not in (captured := capsys.readouterr()).out + captured.err

    imported = tmp_path / "private import.txt"
    imported.write_text("sid=fixture")
    imported.chmod(0o600)
    options = SimpleNamespace(browser=False, cookies_file=imported)
    cli.login(settings, "default", options)
    if os.name == "posix":
        imported.chmod(0o644)
        with pytest.raises(ValueError, match="private regular"):
            cli.login(settings, "default", options)
    assert sessions.Settings().session("default")["user"] == "101"


def test_origin_and_source_validated_before_browser(chromium):
    with pytest.raises(ValueError, match="HTTPS origin"):
        sessions.browser_cookies("https://lms.example.invalid/?")
    with pytest.raises(ValueError, match="lowercase slug"):
        sessions.Settings(URL, "../invalid")
    assert chromium.events == []
