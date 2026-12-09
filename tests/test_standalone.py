import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from brightspace_mcp import cli
from brightspace_mcp.client import Client
from brightspace_mcp.mcp_results import MCPFailure, decode_result
from brightspace_mcp.mcp_server import Backend, create_mcp
from brightspace_mcp.sessions import Settings, parse_cookies
from brightspace_mcp.standalone import Standalone
from brightspace_mcp.store import Store, timestamp

URL = "https://lms.example.invalid"
SOURCE = "brightspace:demo"
DUE = timestamp(datetime.now(UTC) + timedelta(days=2))


@pytest.fixture(autouse=True)
def settings_env(tmp_path, monkeypatch):
    monkeypatch.setenv("BRIGHTSPACE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for key in ("BRIGHTSPACE_URL", "BRIGHTSPACE_HOSTS", "BRIGHTSPACE_COOKIES",
                "BRIGHTSPACE_COOKIE_SOURCE", "CAMPUS_API_HOST", "CAMPUS_ENV_FILE"):
        monkeypatch.delenv(key, raising=False)


class LMS:
    def __init__(self):
        self.requests = []
        self.user = "100"
        self.news_status = 200
        self.news = [{"Id": 14, "Title": "Notice %_", "Body": {"Text": "Studio update"}}]
        self.continuation = "?bookmark=2"
        self.file_content = b"<style>ignore me</style><p>Course document</p>"

    def __call__(self, request):
        self.requests.append(request)
        assert request.method == "GET" and request.url.host == "lms.example.invalid"
        assert request.headers["cookie"] == "test_session=fixture"
        path = request.url.path
        if path == "/d2l/api/versions/":
            return httpx.Response(200, json=[{"ProductCode": "lp", "LatestVersion": "1.50"},
                                            {"ProductCode": "le", "LatestVersion": "1.99"}])
        if path.endswith("/users/whoami"):
            if "/1.43/" in path:
                return httpx.Response(404)
            return httpx.Response(200, json={"Identifier": self.user})
        if path.endswith("/myenrollments/"):
            assert request.url.params["orgUnitTypeId"] == "3"
            if request.url.params.get("bookmark") == "42":
                return httpx.Response(200, json={"Items": [], "PagingInfo": {"HasMoreItems": False}})
            return httpx.Response(200, json={
                "Items": [{"OrgUnit": {"Id": 42, "Name": "Example Course", "Type": {"Id": 3}},
                           "Access": {"IsActive": True, "CanAccess": True}}],
                "PagingInfo": {"Bookmark": "42", "HasMoreItems": True},
            })
        if "/1.82/" in path:
            return httpx.Response(404)

        route = path.removeprefix("/d2l/api/le/1.99/")
        if route == "42/news/":
            return httpx.Response(self.news_status, json=self.news)
        if route == "calendar/events/myEvents/":
            if request.url.params.get("bookmark"):
                return httpx.Response(200, json={"Objects": [], "Next": None})
            assert request.url.params["orgUnitIdsCSV"] == "42"
            assert "startDateTime" in request.url.params and "endDateTime" in request.url.params
            return httpx.Response(200, json={"Objects": [
                {"EventDataInfo": {"CalendarEventId": 9, "OrgUnitId": 42, "Title": "Review session"},
                 "Occurrences": [{"RecurrenceId": 1, "StartDateTime": DUE}]}],
                "Next": self.continuation})
        if route == "42/content/topics/22/file":
            return httpx.Response(200, content=self.file_content, headers={"Content-Type": "text/html"})
        if route in ("42/dropbox/folders/5/attachments/1", "42/dropbox/folders/5/submissions/8/files/3"):
            return httpx.Response(200, content=b"Example file")
        payload = {
            "42/dropbox/folders/": [{"Id": 5, "Name": "Studio assignment", "DueDate": DUE,
                                    "CustomInstructions": {"Text": "Draft the plan"},
                                    "Attachments": [{"FileId": 1, "FileName": "../../escaped.txt", "Size": 12}]}],
            "42/content/toc": {"Modules": [{"ModuleId": 21, "Title": "Week 1", "Topics": [
                {"TopicId": 22, "Title": "Read me", "TypeIdentifier": "File",
                 "Url": "/content/enforced/42/guide.html"}]}]},
            "42/quizzes/": {"Objects": [{"QuizId": 7, "Name": "Practice quiz", "DueDate": DUE,
                                        "Description": {"Text": {"Text": "Practice only"}, "IsDisplayed": True}}],
                            "Next": None},
            "42/grades/values/myGradeValues/": [{"GradeObjectIdentifier": "17", "GradeObjectName": "Example grade",
                                                "DisplayedGrade": "Complete"}],
            "42/classlist/": [{"Identifier": "900", "DisplayName": "Example Member",
                               "ClasslistRoleDisplayName": "Participant", "Email": None}],
            "42/dropbox/folders/5/submissions/mysubmissions/": [
                {"Submissions": [{"Id": 8, "SubmissionDate": DUE,
                                  "Files": [{"FileId": 3, "FileName": "upload.txt", "Size": 12}]}]}],
        }
        return httpx.Response(200, json=payload[route])


@pytest.fixture
def lms():
    return LMS()


def backend(lms):
    settings = Settings(URL, "demo")
    settings.save("demo", URL, parse_cookies("test_session=fixture", URL), "100")
    return Standalone(Settings(), transport=httpx.MockTransport(lms))


def test_all_tools_through_fastmcp(lms):
    local = backend(lms)
    server = create_mcp(local)

    async def tool(name, **args):
        return decode_result(await server.call_tool(f"brightspace_{name}", args))

    async def scenario():
        assert len(await server.list_tools()) == 11
        assert (await tool("status"))["warnings"] == ["auth_unknown", "never_synced"]
        courses = await tool("list_courses")
        assert courses["items"][0]["source"] == SOURCE
        assert courses["items"][0]["course_id"] == "42"
        assert courses["freshness"]["warnings"] == []
        members = await tool("list_classlist", source=SOURCE, course_id="42", role="participant")
        assert members["items"][0]["role"] == "Participant" and "email" not in members["items"][0]
        assert "untrusted" in server.instructions
        found = await tool("search", query="Draft the plan")
        assignment = found["items"][0]["id"]
        assert (await tool("browse", text="%_"))["items"][0]["kind"] == "announcement"
        assert (await tool("browse", text="%z_"))["items"] == []
        upcoming = await tool("upcoming_deadlines", limit=2)
        assert upcoming["next_offset"] == 2
        remaining = await tool("upcoming_deadlines", offset=2)
        assert {x["kind"] for x in upcoming["items"] + remaining["items"]} == {"assignment", "quiz", "event"}
        item = await tool("get_item", item_id=assignment)
        assert item["item"]["body"] == "Draft the plan" and item["content_notice"]
        attachment = item["item"]["attachments"][0]["id"]
        downloaded = await tool("download_file", item_id=attachment)
        path = Path(downloaded["path"])
        assert path.parent == local.settings.data / "downloads"
        assert path.name != "escaped.txt" and path.read_bytes() == b"Example file"
        submissions = await tool("list_submission_files", item_id=assignment)
        assert submissions["items"][0]["filename"] == "upload.txt"
        assert (await tool("download_file", item_id=submissions["items"][0]["item_id"]))["size"] == 12
        updated = await tool("get_item", item_id=assignment)
        assert updated["item"]["data"]["submitted"] is True
        topic = (await tool("browse", kind="content", text="Read me"))["items"][0]
        assert topic["file"]["filename"] == "guide.html"
        assert (await tool("read_file", item_id=topic["id"]))["status"] == "not_downloaded"
        await tool("download_file", item_id=topic["id"])
        file = await tool("read_file", item_id=topic["id"], limit=6)
        assert file["text"] == "Course" and file["next_offset"] == 6
        assert (await tool("read_file", item_id=topic["id"], offset=7))["text"] == "document"
        changes = await tool("recent_changes", since="2000-01-01T00:00:00Z", limit=1)
        assert changes["next_offset"] == 1
        assert changes["items"][0]["change"] == "created"
        counts = (await tool("status"))["sources"][SOURCE]["counts"]
        assert counts == {"announcement": 1, "assignment": 1, "attachment": 1, "content": 2,
                          "course": 1, "event": 1, "grade": 1, "quiz": 1, "submission_file": 1}

    asyncio.run(scenario())


def test_partial_sync_retains_observations_and_rejects_external_next(lms):
    local = backend(lms)
    asyncio.run(local.sync())
    scope = local.scope("demo")
    old, = local.store.select([scope], kind="announcement")
    lms.news_status = 403
    lms.continuation = "https://elsewhere.example.invalid/d2l/api/le/1.99/anything"
    status = asyncio.run(local.sync())
    assert status["error_count"] == 2
    assert local.store.select([scope], kind="announcement") == [old]
    assert local.store.counts(scope)["event"] == 1
    lms.news_status, lms.news = 200, []
    asyncio.run(local.sync())
    assert local.store.get(scope, old["id"])["deleted_at"]
    assert any(row["change"] == "deleted" for row in local.store.changes([scope], "2000-01-01T00:00:00Z", 40, 0))


def test_store_change_lifecycle_and_out_of_order_writers(tmp_path):
    store = Store(tmp_path / "store")
    item = {"id": "brightspace:demo:42:announcement:7", "source": SOURCE, "kind": "announcement",
            "title": "First", "data": {}}
    scope = "first"
    store.snapshot(scope, "42/announcement", "2020", [item])
    first = store.get(scope, item["id"])
    store.snapshot(scope, "42/announcement", "2021", [item])
    second = store.get(scope, item["id"])
    assert second["updated_at"] == first["updated_at"] and second["last_seen"] >= first["last_seen"]
    store.snapshot(scope, "42/announcement", "2022", [dict(item, title="Revised")])
    store.snapshot(scope, "42/announcement", "2023", [])
    store.snapshot(scope, "42/announcement", "2022", [item])
    assert store.get(scope, item["id"])["deleted_at"]
    store.snapshot(scope, "42/announcement", "2024", [item])
    assert store.get(scope, item["id"])["deleted_at"] is None
    assert store.get("different-account", item["id"]) is None
    assert [r["change"] for r in store.changes([scope], "2000-01-01T00:00:00Z", 10, 0)] == [
        "restored", "deleted", "updated", "created"]


@pytest.mark.parametrize("value", [
    "Cookie: test_session=fixture",
    "# Netscape HTTP Cookie File\n#HttpOnly_lms.example.invalid\tFALSE\t/\tTRUE\t0\ttest_session\tfixture",
    '{"cookies":[{"name":"test_session","value":"fixture","domain":"lms.example.invalid"}], "origins":[]}',
])
def test_cookie_formats_and_permissions(value):
    settings = Settings(URL)
    cookies = parse_cookies(value, URL)
    settings.save("default", URL, cookies, "100")
    assert Settings().session("default")["cookies"] == cookies
    assert settings.path.stat().st_mode & 0o777 == 0o600
    assert settings.data.stat().st_mode & 0o777 == 0o700
    settings.path.chmod(0o644)
    with pytest.raises(ValueError, match="private regular"):
        Settings()


def test_cookie_scope_rejects_foreign_expired_and_malformed():
    for value in (
        '[{"name":"test_session","value":"fixture","domain":"other.example.invalid"}]',
        '[{"name":"test_session","value":"fixture","expires":1}]',
        "test_session=test\r\nInjected: value",
    ):
        with pytest.raises(ValueError, match="No usable"):
            parse_cookies(value, URL)


def test_credentials_never_follow_redirect_and_file_limits(monkeypatch):
    def redirect(request):
        assert request.url.host == "lms.example.invalid"
        return httpx.Response(302, headers={"Location": "https://elsewhere.example.invalid/login"})

    async def scenario():
        cookies = parse_cookies("test_session=fixture", URL)
        async with Client(URL, cookies, httpx.MockTransport(redirect)) as client:
            with pytest.raises(MCPFailure, match="brightspace-mcp login"):
                await client.whoami()
        monkeypatch.setattr("brightspace_mcp.client.MAX_FILE", 3)
        async with Client(URL, cookies, httpx.MockTransport(lambda _: httpx.Response(200, content=b"1234"))) as client:
            with pytest.raises(MCPFailure, match="size limit"):
                await client.download("42/content/topics/22/file")

    asyncio.run(scenario())


def test_symlink_is_rejected_before_file_read(lms, tmp_path):
    local = backend(lms)
    asyncio.run(local.sync())
    slug = "demo"
    row, = local.store.select([local.scope(slug)], kind="attachment")
    target = local.file_path(slug, row)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside cache")
    target.symlink_to(outside)
    with pytest.raises(MCPFailure, match="Unsafe"):
        local.read_file(slug, row, 0, 10)
    with pytest.raises(MCPFailure, match="Unsafe"):
        asyncio.run(local.request("POST", f"/brightspace/download/{row['id']}"))


def test_relogin_isolates_previous_account_cache(lms):
    local = backend(lms)
    asyncio.run(local.sync())
    original_scope = local.scope("demo")
    lms.user = "101"
    local.settings.save("demo", URL, parse_cookies("test_session=fixture", URL), lms.user)
    new_backend = Standalone(Settings(), transport=httpx.MockTransport(lms))
    assert original_scope != new_backend.scope("demo")
    assert new_backend.status()["sources"][SOURCE]["counts"] == {}


def test_cli_login_sync_status_and_mode(lms, tmp_path, monkeypatch, capsys):
    transport = httpx.MockTransport(lms)
    monkeypatch.setattr(cli, "Client", lambda *a: Client(*a, transport=transport))
    class MockStandalone(Standalone):
        def __init__(self, *args):
            super().__init__(*args, transport=transport)

    monkeypatch.setattr(cli, "Standalone", MockStandalone)
    cookies = tmp_path / "fixture.txt"
    cookies.write_text("test_session=fixture")
    cli.main(["login", "--url", URL, "--source", "demo", "--cookies-file", str(cookies)])
    assert "Signed in" in capsys.readouterr().out
    cli.main(["sync", "--source", "demo"])
    assert json.loads(capsys.readouterr().out)["sources"][SOURCE]["counts"]["course"] == 1
    cli.main(["status"])
    assert json.loads(capsys.readouterr().out)["auth_state"] == "ok"
    monkeypatch.setenv("CAMPUS_API_HOST", "127.0.0.1")
    assert isinstance(cli.select_backend(), Standalone)
    assert isinstance(cli.select_backend(backend_url="http://127.0.0.1:8765"), Backend)
    assert isinstance(cli.select_backend(mode="bridge"), Backend)
    Path(os.environ["BRIGHTSPACE_DATA_DIR"], "sessions.json").unlink()
    assert isinstance(cli.select_backend(), Backend)
    assert isinstance(cli.select_backend(mode="standalone"), Standalone)


def test_browser_extra_fails_gracefully_when_unavailable(monkeypatch):
    import sys

    from brightspace_mcp.sessions import browser_cookies

    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(ValueError, match="browser extra"):
        browser_cookies(URL)


def test_named_sources_aggregate_and_remain_host_bound(lms):
    local = backend(lms)
    other = "https://other.example.invalid"
    local.settings.save("second", other, parse_cookies("test_session=other-fixture", other), "100")

    def serve(request):
        if request.url.host == "lms.example.invalid":
            return lms(request)
        assert request.url.host == "other.example.invalid"
        assert request.headers["cookie"] == "test_session=other-fixture"
        patched = httpx.Request("GET", request.url.copy_with(host="lms.example.invalid"),
                                headers={"cookie": "test_session=fixture"})
        return lms(patched)

    local = Standalone(Settings(), transport=httpx.MockTransport(serve))
    aggregate = asyncio.run(local.get("/items", kind="course", source="brightspace"))
    assert {r["source"] for r in aggregate} == {SOURCE, "brightspace:second"}
    scoped = asyncio.run(local.get("/items", kind="course", source="brightspace:second"))
    assert len(scoped) == 1 and scoped[0]["url"].startswith(other)


def test_cli_mcp_stdio():
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def scenario():
        env = {key: os.environ[key] for key in ("BRIGHTSPACE_DATA_DIR", "XDG_CONFIG_HOME")}
        params = StdioServerParameters(command=sys.executable, args=["-m", "brightspace_mcp.mcp_server"], env=env)
        async with asyncio.timeout(15):
            async with stdio_client(params) as (incoming, outgoing):
                async with ClientSession(incoming, outgoing) as client:
                    await client.initialize()
                    assert len((await client.list_tools()).tools) == 11
                    result = await client.call_tool("brightspace_status")
                    payload = decode_result(result)
                    assert payload["mode"] == "standalone"
                    assert payload["auth_state"] == "login_required"

    asyncio.run(scenario())
