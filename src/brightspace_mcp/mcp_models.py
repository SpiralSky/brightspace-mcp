"""Typed MCP result models and compact projections for the Brightspace bridge.

Models back FastMCP's outputSchema/structuredContent. Unset optional fields are
omitted from the wire form, so an omitted field is NOT evidence that the source
value is absent; use the ``detailed`` response format to see full records.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_serializer

from .models import ClasslistMember

ResponseFormat = Literal["concise", "detailed"]
EXCERPT_CHARS = 200
STALE_AFTER = timedelta(hours=6)
MAX_ERRORS = 3
MAX_ERROR_CHARS = 200


class Compact(BaseModel):
    """Base model that omits fields that were never set and are None."""

    @model_serializer(mode="wrap")
    def _omit_unset_none(self, handler):
        data = handler(self)
        return {k: v for k, v in data.items() if v is not None or k in self.model_fields_set}


class ItemRecord(Compact):
    """Concise discovery record; ``detailed`` rows pass through as extra fields."""
    model_config = ConfigDict(extra="allow")

    id: str | int | None = None
    source: str | None = None
    kind: str | None = None
    title: str | None = None
    course_id: str | None = None
    course_name: str | None = None
    due_at: str | None = None
    starts_at: str | None = None
    ends_at: str | None = None
    occurred_at: str | None = None
    submitted: bool | None = None
    url: str | None = None
    excerpt: str | None = None
    truncated: bool | None = None
    file: dict[str, Any] | None = None


class CollectionIssue(Compact):
    source: str
    collection: str
    state: str
    attempted_at: str | None = None
    observed_at: str | None = None
    error: str | None = None


class CollectionCoverage(Compact):
    state: Literal["complete", "incomplete"]
    checked: int
    affected: int
    oldest_observed_at: str | None = None
    issues: list[CollectionIssue]
    empty_result: Literal["no_matches", "incomplete"] | None = None


class Freshness(Compact):
    """Compact Brightspace cache freshness; full diagnostics: brightspace_status."""
    auth_state: str | None = None
    guidance: str | None = None
    last_sync_started_at: str | None = None
    last_sync_finished_at: str | None = None
    error_count: int = 0
    errors: list[str] = []
    observed_at: dict[str, str | None] = {}
    warnings: list[str] = []
    coverage: CollectionCoverage | None = None




class ListResult(Compact):
    items: list[ItemRecord]
    content_notice: str | None = None
    next_offset: int | None = None
    freshness: Freshness
    redacted_secrets: int | None = None


class ClasslistResult(Compact):
    source: str
    course_id: str
    course_url: str | None = None
    state: Literal["ok", "never_synced", "denied", "unavailable", "login_required", "refresh_failed"]
    checked_at: str | None = None
    observed_at: str | None = None
    stale: bool
    items: list[ClasslistMember]
    next_offset: int | None = None
    content_notice: str
    freshness: Freshness
    redacted_secrets: int | None = None


class ItemResult(Compact):
    item: ItemRecord
    content_notice: str
    freshness: Freshness
    redacted_secrets: int | None = None


class FileTextResult(Compact):
    model_config = ConfigDict(extra="allow")
    status: str | None = None
    text: str | None = None
    next_offset: int | None = None
    content_notice: str
    freshness: Freshness
    redacted_secrets: int | None = None






def _parse(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def compact_freshness(status: dict, now: datetime | None = None) -> dict:
    """Project /brightspace/status to the compact freshness contract."""
    now = now or datetime.now(UTC)
    auth = status.get("auth") or {}
    sync = status.get("last_sync") or {}
    errors = [str(e) for e in sync.get("errors") or []]
    auth_state = auth.get("state")
    warnings = []
    if auth_state == "login_required":
        warnings.append("login_required")
    elif auth_state != "ok":
        warnings.append("auth_unknown")
    finished = _parse(sync.get("finished_at"))
    if finished is None:
        warnings.append("never_synced")
    elif now - finished > STALE_AFTER:
        warnings.append("stale")
    if errors:
        warnings.append("sync_errors")
    return {
        "auth_state": auth_state,
        "last_sync_started_at": sync.get("started_at"),
        "last_sync_finished_at": sync.get("finished_at"),
        "error_count": len(errors),
        "errors": [e[:MAX_ERROR_CHARS] for e in errors[:MAX_ERRORS]],
        "observed_at": {o["source"]: o.get("last_seen") for o in status.get("observations") or []},
        "warnings": warnings,
    }




def concise_record(row: dict) -> dict:
    """Project an item or change row to a compact discovery record."""
    data = row.get("data") or {}
    out: dict[str, Any] = {"id": row.get("item_id") or row.get("id")}
    for key in ("source", "kind", "title", "course_id", "course_name", "due_at", "starts_at",
                "ends_at", "occurred_at", "url", "deleted_at", "change", "at"):
        if row.get(key) is not None:
            out[key] = row[key]
    if "submitted" in data:
        out["submitted"] = data["submitted"]
    if row.get("fields"):
        out["fields"] = row["fields"]
    if row.get("file"):
        out["file"] = {k: v for k, v in row["file"].items() if k in ("filename", "content_type", "size") and v is not None}
    if row.get("file_filename") is not None:
        out["file"] = {k: v for k, v in (("filename", row["file_filename"]),
                                         ("content_type", row.get("file_content_type")),
                                         ("size", row.get("file_size"))) if v is not None}
    body = row.get("body")
    if body:
        out["excerpt"] = body[:EXCERPT_CHARS]
        out["truncated"] = len(body) > EXCERPT_CHARS
    return out
