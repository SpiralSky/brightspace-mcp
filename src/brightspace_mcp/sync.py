"""Normalize D2L collections and retain per-endpoint observation state."""

from datetime import UTC, datetime, timedelta
from urllib.parse import unquote, urlsplit

from .client import Client, failure
from .mcp_results import MCPFailure
from .models import ClasslistMember
from .sessions import LOGIN
from .store import timestamp

ENDPOINTS = {
    "assignment": "dropbox/folders/",
    "content": "content/toc",
    "announcement": "news/",
    "quiz": "quizzes/",
    "grade": "grades/values/myGradeValues/",
    "classlist": "classlist/",
}


def numeric(value) -> str:
    value = str(value)
    if not value.isascii() or not value.isdecimal() or len(value) > 32:
        raise ValueError("Brightspace returned an invalid resource ID.")
    return value


def date(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return timestamp(parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC))


def text(value):
    if isinstance(value, dict):
        return text(value.get("Text") or value.get("Html"))
    return value if isinstance(value, str) else None


def children(row, key):
    items = row.get(key, [])
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ValueError("Brightspace returned an invalid nested collection.")
    return items


class Course:
    def __init__(self, source, url, course_id, name):
        self.source, self.url, self.id, self.name = source, url, course_id, name

    def item(self, kind, identifier, title, page, raw=None, **data):
        raw = raw or {}
        return {
            "id": f"{self.source}:{self.id}:{kind}:{identifier}", "source": self.source,
            "kind": kind, "title": text(title) or "", "url": self.url + page,
            "course_id": self.id, "course_name": self.name,
            "body": text(raw.get("Description") or raw.get("CustomInstructions") or raw.get("Instructions") or raw.get("Body")),
            "due_at": date(raw.get("DueDate") or (raw.get("EndDate") if kind == "quiz" else None)),
            "starts_at": date(raw.get("StartDate") or raw.get("StartDateTime")),
            "ends_at": date(raw.get("EndDate") or raw.get("EndDateTime")),
            "occurred_at": date(raw.get("PublishDate") or raw.get("ReleasedDate") or raw.get("SubmissionDate")),
            "data": {k: v for k, v in data.items() if v is not None},
        }

    def content(self, nodes, path=(), *, topic=False):
        for raw in nodes:
            identifier = numeric(raw.get("TopicId" if topic else "ModuleId", raw.get("Id")))
            title = text(raw.get("Title")) or ""
            page = f"/d2l/le/content/{self.id}/viewContent/{identifier}/View" if topic else (
                f"/d2l/le/content/{self.id}/Home?itemIdentifier=D2L.LE.Content.ContentObject.ModuleCO-{identifier}")
            row = self.item("content", ("topic-" if topic else "module-") + identifier, title, page,
                            raw, module_path=list(path), type="topic" if topic else "module")
            resource = urlsplit(raw.get("Url") or "")
            is_file = raw.get("TopicType", raw.get("Type")) in (1, "1", "File")
            if topic and (is_file or (not resource.netloc and resource.path.startswith("/content/enforced/"))):
                name = unquote(resource.path.rsplit("/", 1)[-1]) or title
                row["file"] = {"filename": name}
                row["file_route"] = f"{self.id}/content/topics/{identifier}/file"
                row["file_version"] = raw.get("LastModifiedDate") or raw.get("LastModified")
            yield row
            if not topic:
                yield from self.content(children(raw, "Modules"), (*path, title))
                yield from self.content(children(raw, "Topics"), (*path, title), topic=True)

    def records(self, kind, rows):
        if kind == "content":
            return list(self.content(rows))
        records = []
        for raw in rows:
            id_key = {"quiz": "QuizId", "grade": "GradeObjectIdentifier"}.get(kind, "Id")
            identifier = numeric(raw.get(id_key, raw.get("Id")))
            title = raw.get("Name") or raw.get("Title") or raw.get("GradeObjectName")
            if kind == "assignment":
                page = f"/d2l/lms/dropbox/user/folder_submit_files.d2l?db={identifier}&ou={self.id}"
                submitted = raw.get("IsSubmitted")
                availability = raw.get("Availability") or {}
                row = self.item(kind, identifier, title, page, {**raw, **availability},
                                submitted=submitted if isinstance(submitted, bool) else None)
                row["submission_route"] = f"{self.id}/dropbox/folders/{identifier}/submissions/mysubmissions/"
                records.append(row)
                for item in children(raw, "Attachments"):
                    fid = numeric(item.get("FileId"))
                    attachment = self.item("attachment", f"assignment-{identifier}-{fid}", item.get("FileName"),
                                           page, parent_item_id=row["id"])
                    attachment["file"] = {"filename": attachment["title"], "size": item.get("Size")}
                    attachment["file_route"] = f"{self.id}/dropbox/folders/{identifier}/attachments/{fid}"
                    records.append(attachment)
            elif kind == "announcement":
                page = f"/d2l/le/news/{self.id}/{identifier}/view"
                records.append(self.item(kind, identifier, title, page, raw))
            elif kind == "quiz":
                page = f"/d2l/lms/quizzing/user/quizzes_list.d2l?ou={self.id}"
                records.append(self.item(kind, identifier, title, page, raw,
                                         time_limit_min=(raw.get("SubmissionTimeLimit") or {}).get("TimeLimitValue", raw.get("TimeLimit"))))
            elif kind == "grade":
                page = f"/d2l/lms/grades/my_grades/main.d2l?ou={self.id}"
                records.append(self.item(kind, identifier, title, page, raw, displayed=raw.get("DisplayedGrade"),
                                         points=raw.get("PointsNumerator"), out_of=raw.get("PointsDenominator"),
                                         weighted=raw.get("WeightedNumerator"),
                                         weighted_out_of=raw.get("WeightedDenominator")))
        return records


def classlist(rows):
    fields = {
        "Identifier": "identifier", "DisplayName": "display_name", "Email": "email",
        "ClasslistRoleDisplayName": "role", "RoleId": "role_id", "FirstName": "first_name", "LastName": "last_name",
        "ProfileIdentifier": "profile_identifier", "Username": "username", "OrgDefinedId": "org_defined_id",
        "Pronouns": "pronouns",
    }
    result = []
    for row in rows:
        member = {local: row[key] for key, local in fields.items() if row.get(key) is not None}
        member["identifier"] = numeric(member.get("identifier", row.get("UserId")))
        result.append(ClasslistMember.model_validate(member).model_dump())
    return sorted(result, key=lambda r: (r.get("display_name", "").casefold(), r["identifier"]))


def calendar(courses, rows):
    result = []
    for raw in rows:
        event = raw.get("EventDataInfo") or raw.get("Event") or raw
        identifier = numeric(event.get("CalendarEventId", event.get("Id")))
        cid = numeric(event.get("OrgUnitId"))
        if cid not in courses:
            raise ValueError("Brightspace returned an event outside the requested courses.")
        course = courses[cid]
        for occurrence in children(raw, "Occurrences") if "Occurrences" in raw else [event]:
            details = {**event, **occurrence}
            start = details.get("StartDateTime") or details.get("StartDay")
            end = details.get("EndDateTime") or details.get("EndDay")
            recurrence = occurrence.get("RecurrenceId")
            key = f"{identifier}-{numeric(recurrence)}" if recurrence else identifier
            title = details.get("Title") or details.get("Name")
            row = course.item("event", key, title, f"/d2l/le/calendar/{cid}/event/{identifier}/detailsview",
                              {**details, "DueDate": details.get("DueDate") or start,
                               "StartDate": start, "EndDate": end})
            result.append(row)
    return result


def error_message(exc):
    return exc.detail.message if isinstance(exc, MCPFailure) else "Brightspace returned an invalid resource."


async def synchronize(store, scope, source, url, client: Client, expected_user: str, *, started=None):
    start = started or timestamp()
    store.snapshot(scope, "sync", start, error="refresh_interrupted", payload={"auth": "unknown", "errors": []})
    auth = "unknown"
    try:
        if await client.whoami() != expected_user:
            raise failure("login_required", LOGIN)
        auth = "ok"
        store.snapshot(scope, "sync", start, error="refresh_interrupted", payload={"auth": auth, "errors": []})
        enrollments = await client.collection("lp", "enrollments/myenrollments/", params={"orgUnitTypeId": 3})
        courses = {}
        active = {}
        for row in enrollments:
            org = row["OrgUnit"]
            org_type = (org.get("Type") or {}).get("Id")
            if org_type is not None and str(org_type) != "3":
                continue
            cid = numeric(org["Id"])
            course = Course(source, url, cid, text(org.get("Name")) or "")
            courses[cid] = course
            access = row.get("Access") or {}
            if access.get("CanAccess") is not False and access.get("IsActive") is not False:
                active[cid] = course
    except (MCPFailure, ValueError, KeyError, TypeError, AttributeError) as exc:
        message = error_message(exc)
        store.snapshot(scope, "sync", start, error=message, payload={
            "auth": "login_required" if isinstance(exc, MCPFailure) and exc.detail.code == "login_required" else auth,
            "errors": [message],
        })
        return
    store.snapshot(scope, "courses", start, [
        course.item("course", cid, course.name, f"/d2l/home/{cid}") for cid, course in courses.items()
    ], payload={"active_course_ids": sorted(active)})
    errors = []
    auth = "ok"
    previous = store.observations(scope)
    for bucket in previous:
        if "/" in bucket:
            cid, kind = bucket.split("/", 1)
            if cid not in courses:
                payload = [] if kind == "classlist" else {} if kind.startswith("submissions-") else None
                store.snapshot(scope, bucket, start, [], payload=payload)
            elif cid not in active:
                store.snapshot(scope, bucket, start, error="inactive_course")
    for cid, course in active.items():
        for kind, route in ENDPOINTS.items():
            bucket = f"{cid}/{kind}"
            try:
                rows = await client.collection("le", f"{cid}/{route}", key="Modules" if kind == "content" else "Items")
                if kind == "classlist":
                    store.snapshot(scope, bucket, start, payload=classlist(rows))
                else:
                    store.snapshot(scope, bucket, start, course.records(kind, rows))
            except (MCPFailure, ValueError, TypeError, AttributeError, RecursionError) as exc:
                message = error_message(exc)
                errors.append(f"{kind} in course {cid}: {message}")
                state = exc.detail.code if isinstance(exc, MCPFailure) else "invalid_response"
                store.snapshot(scope, bucket, start, error=state)
                if isinstance(exc, MCPFailure) and (state in ("login_required", "unavailable")
                                                    or exc.detail.status_code == 429):
                    auth = "login_required" if state == "login_required" else "ok"
                    store.snapshot(scope, "sync", start, error=message, payload={"auth": auth, "errors": errors})
                    return
    try:
        # Calendar records are recurring. Use a stable daily window and never infer deletion
        # for an occurrence that simply aged out of that window.
        now = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        if active:
            params = {"orgUnitIdsCSV": ",".join(active), "startDateTime": timestamp(now - timedelta(days=366)),
                      "endDateTime": timestamp(now + timedelta(days=367))}
            events = calendar(active, await client.collection("le", "calendar/events/myEvents/", params=params))
        else:
            events = []
        store.snapshot(scope, "calendar", start, events,
                       preserve_before=timestamp(now - timedelta(days=366)))
    except (MCPFailure, ValueError, TypeError, AttributeError) as exc:
        message = error_message(exc)
        errors.append(f"calendar: {message}")
        store.snapshot(scope, "calendar", start,
                       error=exc.detail.code if isinstance(exc, MCPFailure) else "invalid_response")
        if isinstance(exc, MCPFailure) and exc.detail.code == "login_required":
            auth = "login_required"
    store.snapshot(scope, "sync", start, payload={"auth": auth, "errors": errors})
