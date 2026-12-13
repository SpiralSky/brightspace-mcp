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


def test_standalone_recovery_instructions(lms):
    instructions = create_mcp(backend(lms)).instructions
    assert "brightspace-mcp login" in instructions and "sync the affected source" in instructions
    assert "restart the MCP server" in instructions and "Campus backend" not in instructions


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
    cookies.chmod(0o600)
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


def test_cli_mcp_stdio(tmp_path, lms, monkeypatch):
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from brightspace_mcp.setup import client_config, standalone_launch

    local = backend(lms)
    asyncio.run(local.sync())
    scope = local.scope("demo")
    courses = local.store.select([scope], kind="course")
    other = dict(courses[0], id=SOURCE + ":43:course:43", course_id="43", title="Another example")
    started = local.store.observations(scope)["sync"]["attempted"]
    local.store.snapshot(scope, "courses", started, [*courses, other], payload={"active_course_ids": ["42"]})
    launcher = tmp_path / "launcher with spaces" / "brightspace-mcp"
    launcher.parent.mkdir()
    src = Path(__file__).resolve().parents[1] / "src"
    launcher.write_text(f"""#!{sys.executable}
import sys
sys.path.insert(0, {str(src)!r})
import httpx
async def reject(*args, **kwargs):
    raise AssertionError("Unexpected network request in stdio smoke test")
httpx.AsyncHTTPTransport.handle_async_request = reject
from brightspace_mcp.cli import main
main()
""")
    launcher.chmod(0o700)
    monkeypatch.setattr(sys, "argv", [str(launcher)])
    monkeypatch.setattr("mcp.client.stdio.get_default_environment", lambda: {"HOME": str(tmp_path)})
    launch = standalone_launch(local.settings, "demo")
    config = json.loads(client_config("claude", launch))["mcpServers"]["brightspace"]

    async def scenario():
        env = {**config["env"], "XDG_CONFIG_HOME": os.environ["XDG_CONFIG_HOME"], "PYTHONDONTWRITEBYTECODE": "1"}
        params = StdioServerParameters(command=config["command"], args=config["args"], env=env)
        async with asyncio.timeout(15):
            async with stdio_client(params) as (incoming, outgoing):
                async with ClientSession(incoming, outgoing) as client:
                    await client.initialize()
                    assert len((await client.list_tools()).tools) == 11
                    status = decode_result(await client.call_tool("brightspace_status"))
                    assert status["mode"] == "standalone" and status["auth_state"] == "ok"

                    async def call(name, **kwargs):
                        return decode_result(await client.call_tool("brightspace_" + name, kwargs))

                    first = await call("list_courses", limit=1)
                    assert first["next_offset"] == 1
                    second = await call("list_courses", limit=1, offset=first["next_offset"])
                    courses = first["items"] + second["items"]
                    assert {row["course_id"] for row in courses} == {"43", "42"}
                    assert second.get("next_offset") is None
                    course = next(row for row in courses if row["course_id"] == "42")
                    deadlines = await call("upcoming_deadlines", source=course["source"], course_id=course["course_id"])
                    assert {row["kind"] for row in deadlines["items"]} == {"assignment", "quiz", "event"}
                    assert deadlines["freshness"]["coverage"]["state"] == "complete"

    asyncio.run(scenario())


def test_selected_source_fastmcp_readiness_does_not_include_unsigned_host(lms):
    local = backend(lms)
    local.settings.hosts["unsigned"] = "https://unsigned.example.invalid"
    server = create_mcp(local)

    async def scenario():
        selected = decode_result(await server.call_tool("brightspace_list_courses", {"source": SOURCE}))
        assert selected["items"][0]["course_id"] == "42"
        assert selected["freshness"]["auth_state"] == "ok"
        assert selected["freshness"]["warnings"] == []
        aggregate = decode_result(await server.call_tool("brightspace_list_courses", {}))
        assert "login_required" in aggregate["freshness"]["warnings"]

    asyncio.run(scenario())


def test_scoped_deadline_observations_and_recovery(lms, monkeypatch):
    local = backend(lms)
    server = create_mcp(local)
    clock = datetime.fromisoformat(DUE) - timedelta(days=2)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock

    for module in ("standalone", "store", "sync"):
        monkeypatch.setattr(f"brightspace_mcp.{module}.datetime", Clock)

    async def tool(name, **args):
        return decode_result(await server.call_tool("brightspace_" + name, args))

    async def scenario():
        nonlocal clock
        never = (await tool("status"))["warnings"]
        assert never == ["auth_unknown", "never_synced"]
        await local.sync()
        scope = local.scope("demo")
        clock += timedelta(hours=6, seconds=1)
        stale = await local.freshness(source=SOURCE, kind="assignment", days=14)
        assert stale["coverage"]["issues"][0]["state"] == "stale"
        assert stale["coverage"]["oldest_observed_at"]
        lms.news_status = 403
        lms.continuation = "https://unexpected.example.invalid/d2l/api/le/1.99/calendar"
        await local.sync()
        narrowed = await tool("upcoming_deadlines", source=SOURCE, course_id="42", kind="assignment", days=0, overdue_days=0)
        assert narrowed["items"] == [] and narrowed["freshness"]["coverage"]["empty_result"] == "no_matches"
        failed = await tool("upcoming_deadlines", source=SOURCE, course_id="42", days=0, overdue_days=0)
        assert failed["freshness"]["coverage"]["empty_result"] == "incomplete"
        assert [issue["collection"] for issue in failed["freshness"]["coverage"]["issues"]] == ["calendar"]
        assert failed["freshness"]["coverage"]["issues"][0]["observed_at"]

        clock += timedelta(minutes=6)
        start = timestamp()
        local.store.snapshot(scope, "sync", start, error="refresh_interrupted", payload={"auth": "ok"})
        courses = local.store.select([scope], kind="course")
        local.store.snapshot(scope, "courses", start, courses, payload={"active_course_ids": ["42"]})
        interrupted = await tool("upcoming_deadlines", source=SOURCE, course_id="42", kind="quiz")
        assert interrupted["items"]
        assert interrupted["freshness"]["coverage"]["issues"][0]["state"] == "interrupted"
        assert "refresh_incomplete" in interrupted["freshness"]["warnings"]

        # An inactive course can keep old records through a failed calendar refresh.
        clock += timedelta(seconds=1)
        local.store.snapshot(scope, "courses", timestamp(), courses, payload={"active_course_ids": []})
        inactive = await tool("upcoming_deadlines", source=SOURCE, course_id="42")
        assert inactive["items"] == [] and inactive["freshness"]["coverage"]["empty_result"] == "no_matches"

        lms.news_status, lms.continuation = 200, "?bookmark=2"
        clock += timedelta(minutes=6)
        await local.sync()
        recovered = await tool("upcoming_deadlines", source=SOURCE, course_id="42", days=365, overdue_days=365)
        assert {row["kind"] for row in recovered["items"]} == {"assignment", "quiz", "event"}
        assert recovered["freshness"]["coverage"]["state"] == "complete"

    asyncio.run(scenario())


def test_unconfigured_expired_and_item_scoped_readiness(lms):
    async def scenario():
        empty = create_mcp(Standalone(Settings()))
        response = decode_result(await empty.call_tool("brightspace_list_courses", {}))
        assert response["freshness"]["warnings"] == ["login_required", "never_synced", "unconfigured"]
        assert response["freshness"]["coverage"]["empty_result"] == "incomplete"

        local = backend(lms)
        await local.sync()
        local.settings.hosts["unsigned"] = "https://unsigned.example.invalid"
        server = create_mcp(local)
        item_id = SOURCE + ":42:assignment:5"
        result = decode_result(await server.call_tool("brightspace_get_item", {"item_id": item_id}))
        assert result["freshness"]["auth_state"] == "ok"
        with pytest.raises(MCPFailure) as error:
            decode_result(await server.call_tool("brightspace_get_item", {"item_id": "brightspace:demo"}))
        assert error.value.detail.code == "invalid_arguments"

        lms.user = "999"
        await local.sync(SOURCE)
        expired = decode_result(await server.call_tool("brightspace_list_courses", {"source": SOURCE}))
        assert expired["items"] and "login_required" in expired["freshness"]["warnings"]
        changes = decode_result(await server.call_tool("brightspace_recent_changes",
                                                        {"since": "2000-01-01T00:00:00Z"}))
        assert set(changes["freshness"]["observed_at"]) == {SOURCE, "brightspace:unsigned"}

    asyncio.run(scenario())


def test_legacy_course_scoping_and_bounded_failure_samples(lms):
    local = backend(lms)

    async def scenario():
        await local.sync()
        scope = local.scope("demo")
        start = local.store.observations(scope)["sync"]["attempted"]
        course, = local.store.select([scope], kind="course")
        courses = [course] + [
            dict(course, id=f"{SOURCE}:{cid}:course:{cid}", course_id=str(cid))
            for cid in range(50, 62)
        ]
        # An older snapshot has course rows and observations, with no active-course metadata.
        with local.store.connect() as db:
            db.execute("UPDATE observations SET payload=NULL WHERE scope=? AND bucket='courses'", (scope,))
        local.store.snapshot(scope, "courses", start, courses)
        for cid in range(50, 62):
            local.store.snapshot(scope, f"{cid}/quiz", start, error="denied")
        healthy = await local.freshness(source=SOURCE, course_id="42", kind="quiz", days=14)
        assert healthy["coverage"]["state"] == "complete"
        aggregate = await local.freshness(source=SOURCE, kind="quiz", days=14)
        assert aggregate["error_count"] == 12
        assert aggregate["coverage"]["affected"] == 12
        assert len(aggregate["coverage"]["issues"]) == 8
        assert len(aggregate["errors"]) == 3

        # A crash before the legacy sync row is updated also leaves older buckets incomplete.
        local.store.snapshot(scope, "courses", timestamp(), courses)
        interrupted = await local.freshness(source=SOURCE, course_id="42", kind="quiz", days=14)
        assert "refresh_incomplete" in interrupted["warnings"]

    asyncio.run(scenario())
