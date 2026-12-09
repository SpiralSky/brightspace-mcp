"""Local backend for the shared MCP tools."""

import asyncio
import hashlib
import json
import os
import re
import stat
import tempfile
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

from .client import MAX_FILE, Client, failure
from .mcp_models import ClasslistResult, compact_freshness
from .mcp_results import MCPFailure
from .mcp_safety import UNTRUSTED_NOTICE
from .sessions import LOGIN, Settings, parse_cookies, private_dir
from .store import Store, encode, timestamp
from .sync import Course, children, date, numeric, synchronize

REFRESH_AFTER = timedelta(hours=6)
RETRY_AFTER = timedelta(minutes=5)
MAX_TEXT = 2 * 1024 * 1024
TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".log", ".rst"}


def digest(value) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


class Standalone:
    def __init__(self, settings: Settings | None = None, transport=None):
        self.settings = settings or Settings()
        self.transport = transport
        self.store = Store(self.settings.data)
        self.lock = asyncio.Lock()
        self.accounts = {}
        self.env_cookies = os.environ.get("BRIGHTSPACE_COOKIES")
        self.env_slug = os.environ.get("BRIGHTSPACE_COOKIE_SOURCE", "default")

    @asynccontextmanager
    async def lifespan(self, _server):
        yield

    def slugs(self, source="brightspace"):
        if source == "brightspace":
            return list(self.settings.hosts)
        slug = source.removeprefix("brightspace:")
        if slug not in self.settings.hosts:
            raise failure("invalid_arguments", "Unknown Brightspace source. Check brightspace_status.")
        return [slug]

    def cookies(self, slug):
        if self.env_cookies and slug == self.env_slug:
            return parse_cookies(self.env_cookies, self.settings.hosts[slug])
        return self.settings.session(slug).get("cookies", [])

    def account(self, slug):
        if self.env_cookies and slug == self.env_slug:
            return self.accounts.get(slug)
        return self.settings.session(slug).get("user")

    def scope(self, slug):
        user = self.account(slug)
        return digest([slug, self.settings.hosts[slug], user]) if user else None

    def client(self, slug):
        cookies = self.cookies(slug)
        if not cookies:
            raise failure("login_required", LOGIN)
        return Client(self.settings.hosts[slug], cookies, transport=self.transport)

    async def _sync(self, slug, force):
        async with self.lock:
            scope = self.scope(slug)
            observations = self.store.observations(scope) if scope else {}
            sync = observations.get("sync", {})
            if not force and sync:
                now = datetime.now(UTC)
                if now - datetime.fromisoformat(sync["attempted"]) < RETRY_AFTER:
                    return
                # Feature permissions may be consistently limited by the institution.
                if not sync["error"] and sync["seen"] and now - datetime.fromisoformat(sync["seen"]) < REFRESH_AFTER:
                    return
            if not self.cookies(slug):
                return
            async with self.client(slug) as client:
                try:
                    if self.env_cookies and slug == self.env_slug:
                        self.accounts[slug] = await client.whoami()
                except MCPFailure as exc:
                    self.accounts.pop(slug, None)
                    self.store.snapshot(self._pending_scope(slug), "sync", timestamp(), error=exc.detail.message,
                                        payload={"auth": exc.detail.code, "errors": [exc.detail.message]})
                    return
                scope = self.scope(slug)
                started = timestamp()
                try:
                    async with asyncio.timeout(None if force else 25):
                        await synchronize(self.store, scope, f"brightspace:{slug}",
                                          self.settings.hosts[slug], client, self.account(slug))
                except TimeoutError:
                    message = "On-demand sync timed out. Run brightspace-mcp sync for a full refresh."
                    courses_seen = self.store.observations(scope).get("courses", {}).get("seen")
                    self.store.snapshot(scope, "sync", started, error=message,
                                        payload={"auth": "ok" if courses_seen else "unknown", "errors": [message]})

    def _pending_scope(self, slug):
        return digest([slug, self.settings.hosts[slug], self.env_cookies, "pending"])

    async def sync(self, source="brightspace", *, force=True):
        for slug in self.slugs(source):
            await self._sync(slug, force)
        return self.status(source)

    def status(self, source="brightspace"):
        sources = {}
        observations = []
        errors = []
        starts, finishes = [], []
        for slug in self.slugs(source):
            url = self.settings.hosts[slug]
            name = f"brightspace:{slug}"
            scope = self.scope(slug)
            sections = self.store.observations(scope or self._pending_scope(slug))
            sync = sections.get("sync", {})
            details = json.loads(sync.get("payload") or "{}")
            seen = sync.get("seen")
            last_courses = sections.get("courses", {}).get("seen")
            state = details.get("auth") or ("unknown" if self.cookies(slug) else "login_required")
            sources[name] = {
                "url": url, "auth_state": state, "last_sync_started_at": sync.get("attempted"),
                "last_sync_finished_at": seen, "counts": self.store.counts(scope) if scope else {},
                "errors": details.get("errors", []),
                "observations": {key: {k: v for k, v in entry.items() if k not in ("bucket", "payload")}
                                 for key, entry in sections.items() if key != "sync"},
            }
            observations.append({"source": name, "last_seen": last_courses})
            errors.extend(f"{name}: {error}" for error in details.get("errors", []))
            if sync:
                starts.append(sync["attempted"])
            if seen:
                finishes.append(seen)
        states = {s["auth_state"] for s in sources.values()}
        auth = "login_required" if not states or "login_required" in states else "ok" if states == {"ok"} else "unknown"
        status = {"mode": "standalone", "auth": {"state": auth}, "sources": sources,
                  "last_sync": {"started_at": max(starts, default=None), "finished_at": min(finishes, default=None),
                                "errors": errors}, "observations": observations}
        freshness = compact_freshness(status)
        if any(source["last_sync_finished_at"] is None for source in sources.values()):
            freshness["warnings"] = list(dict.fromkeys([*freshness["warnings"], "never_synced"]))
        status.update(freshness)
        if auth != "ok" or not finishes:
            status["guidance"] = LOGIN if auth == "login_required" else "Run brightspace-mcp sync."
        return status

    async def freshness(self):
        status = self.status()
        keys = ("auth_state", "last_sync_started_at", "last_sync_finished_at", "error_count",
                "errors", "observed_at", "warnings")
        return {key: status[key] for key in (*keys, "guidance") if key in status}

    async def get(self, path, **params):
        if path == "/brightspace/status":
            return self.status()
        if path.startswith("/items/"):
            slug, row = await self.item(unquote(path.split("/")[2]))
            if path.endswith("/file-text"):
                return self.read_file(slug, row, **params)
            row["attachments"] = self.store.select([self.scope(slug)], parent=row["id"], kind="attachment", limit=100)
            return row
        source = params.pop("source", "brightspace")
        await self.sync(source, force=False)
        scopes = [scope for slug in self.slugs(source) if (scope := self.scope(slug))]
        params = {k: v for k, v in params.items() if v is not None and k != "response_format"}
        if path == "/changes":
            return self.store.changes(scopes, **params)
        return self.store.select(scopes, **params)

    async def item(self, item_id):
        _, slug, *_ = item_id.split(":")
        source = f"brightspace:{slug}"
        await self.sync(source, force=False)
        scope = self.scope(slug)
        if not scope:
            raise failure("login_required", LOGIN)
        row = self.store.get(scope, item_id)
        if not row:
            raise failure("not_found", "Item missing from the Brightspace cache. Run brightspace-mcp sync.")
        return slug, row

    async def classlist(self, source, course_id, role, limit, offset):
        if source == "brightspace":
            slugs = self.slugs()
            if len(slugs) != 1:
                raise failure("invalid_arguments", "Use the named source returned by brightspace_list_courses.")
            source = f"brightspace:{slugs[0]}"
        slug, = self.slugs(source)
        await self.sync(source, force=False)
        scope = self.scope(slug)
        entry = self.store.observations(scope).get(f"{course_id}/classlist", {}) if scope else {}
        seen, error = entry.get("seen"), entry.get("error")
        state = ("login_required" if not scope else "denied" if error == "denied" else
                 "login_required" if error == "login_required" else "refresh_failed" if error else
                 "ok" if seen else "never_synced")
        rows = json.loads(entry.get("payload") or "[]")
        if role:
            rows = [row for row in rows if row.get("role", "").casefold() == role.casefold()]
        return ClasslistResult(source=source, course_id=course_id,
                               course_url=f"{self.settings.hosts[slug]}/d2l/lms/classlist/classlist.d2l?ou={course_id}",
                               state=state, checked_at=entry.get("attempted"), observed_at=seen,
                               stale=state != "ok" or datetime.now(UTC) - datetime.fromisoformat(seen) > REFRESH_AFTER,
                               items=rows[offset:offset + limit],
                               next_offset=offset + limit if offset + limit < len(rows) else None,
                               content_notice=UNTRUSTED_NOTICE, freshness=await self.freshness())

    async def request(self, method, path, **_params):
        # The shared tool interface names these legacy bridge operations POST.
        # Standalone resolves them to GET-only D2L routes.
        if method != "POST":
            raise failure("invalid_arguments", "Unknown standalone operation.")
        _, _, operation, item_id = path.split("/", 3)
        slug, row = await self.item(unquote(item_id))
        if row["deleted_at"]:
            raise failure("not_found", "This item was removed from the current Brightspace inventory.")
        if operation == "submission-files":
            return await self.submission_files(slug, row)
        if operation != "download":
            raise failure("invalid_arguments", "Unknown standalone operation.")
        if not row.get("file_route"):
            raise failure("invalid_arguments", "This Brightspace item has no downloadable file.")
        target = self.file_path(slug, row)
        if not target.exists():
            async with self.client(slug) as client:
                await self.check_account(slug, client)
                data, mime = await client.download(row["file_route"])
            if mime == "text/html" and re.search(rb'<(?:form|input)\b', data[:8192], re.I) and re.search(
                    rb'login|sign.?in|password', data[:8192], re.I):
                raise failure("login_required", LOGIN)
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as file:
                pending = Path(file.name)
                try:
                    file.write(data)
                    file.close()
                    pending.replace(target)
                finally:
                    pending.unlink(missing_ok=True)
        return {"status": "ok", "item_id": row["id"], "path": str(target),
                "filename": row["file"]["filename"], "size": target.stat().st_size}

    async def check_account(self, slug, client):
        if await client.whoami() != self.account(slug):
            raise failure("login_required", LOGIN)

    async def submission_files(self, slug, row):
        route = row.get("submission_route")
        if not route:
            raise failure("invalid_arguments", "Use an assignment ID returned by Brightspace.")
        start = timestamp()
        async with self.client(slug) as client:
            await self.check_account(slug, client)
            entities = await client.collection("le", route)
        course = Course(row["source"], self.settings.hosts[slug], row["course_id"], row["course_name"])
        files, submitted_dates = [], []
        # D2L returns EntityDropbox objects, each containing submissions and their files.
        for entity in entities:
            for submission in children(entity, "Submissions"):
                sid = numeric(submission.get("Id"))
                submitted_dates.append(date(submission.get("SubmissionDate")))
                for item in children(submission, "Files"):
                    fid = numeric(item.get("FileId"))
                    folder = route.split("/")[3]
                    file = course.item("submission_file", f"{folder}-{sid}-{fid}", item.get("FileName"),
                                       row["url"].removeprefix(course.url), submission, parent_item_id=row["id"])
                    file["file"] = {"filename": file["title"], "size": item.get("Size")}
                    file["file_route"] = f"{route.split('/submissions/')[0]}/submissions/{sid}/files/{fid}"
                    files.append(file)
        self.store.snapshot(self.scope(slug), f"{course.id}/submissions-{row['id']}", start, files,
                            payload={"submitted": bool(submitted_dates),
                                     "last_submitted_at": max(filter(None, submitted_dates), default=None)})
        return {"status": "ok", "items": [{"item_id": file["id"], **file["file"]} for file in files]}

    def file_path(self, slug, row):
        root = private_dir(self.settings.data / "downloads")
        filename = row["file"]["filename"]
        # Remote names only contribute a short extension. The stem is local and collision-resistant.
        suffix = Path(filename).suffix.lower()
        suffix = suffix if re.fullmatch(r"\.[a-z0-9]{1,12}", suffix) else ".bin"
        identity = digest([self.scope(slug), row["id"], row["updated_at"]])
        target = root / (identity + suffix)
        if target.is_symlink() or (target.exists() and not stat.S_ISREG(target.stat().st_mode)):
            raise failure("invalid_arguments", "Unsafe Brightspace download destination.")
        return target

    def read_file(self, slug, row, offset, limit):
        if not row.get("file_route") or row["deleted_at"]:
            return {"status": "unsupported"}
        path = self.file_path(slug, row)
        if not path.exists():
            return {"status": "not_downloaded"}
        if path.suffix not in TEXT_EXTENSIONS:
            return {"status": "unsupported"}
        # Never follow a symbolic link, even if the path changes after validation.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                return {"status": "unsupported"}
            data = file.read(MAX_TEXT + 1)
        truncated = len(data) > MAX_TEXT
        text = data[:MAX_TEXT].decode("utf-8-sig", errors="replace").replace("\x00", "")
        if path.suffix in (".html", ".htm"):
            parser = HTMLText()
            parser.feed(text)
            text = " ".join(parser.parts)
        return {"status": "ok" if text.strip() else "no_text", "text": text[offset:offset + limit],
                "next_offset": offset + limit if offset + limit < len(text) else None, "truncated": truncated}


class HTMLText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())
