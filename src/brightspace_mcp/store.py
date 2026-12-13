"""Transactional SQLite snapshots, scoped to a configured host and account."""

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta

from .models import clean_text
from .sessions import private_dir


def timestamp(value: datetime | None = None) -> str:
    return (value or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def encode(value) -> str:
    return json.dumps(clean_text(value), sort_keys=True, ensure_ascii=True)


class Store:
    def __init__(self, directory):
        self.path = private_dir(directory) / "cache.db"
        if self.path.is_symlink():
            raise ValueError("The Brightspace cache must not be a symlink.")
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS items (
                    scope TEXT, id TEXT, bucket TEXT, source TEXT, kind TEXT, course TEXT,
                    due TEXT, payload TEXT NOT NULL, last_seen TEXT NOT NULL,
                    updated_at TEXT NOT NULL, deleted_at TEXT, PRIMARY KEY (scope, id)
                );
                CREATE INDEX IF NOT EXISTS items_bucket ON items(scope, bucket);
                CREATE INDEX IF NOT EXISTS items_filter ON items(scope, kind, course, deleted_at);
                CREATE TABLE IF NOT EXISTS changes (scope TEXT, at TEXT, payload TEXT);
                CREATE INDEX IF NOT EXISTS changes_time ON changes(scope, at);
                CREATE TABLE IF NOT EXISTS observations (
                    scope TEXT, bucket TEXT, attempted TEXT, seen TEXT, error TEXT, payload TEXT,
                    PRIMARY KEY (scope, bucket)
                );
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def snapshot(self, scope, bucket, started, rows=None, *, error=None, payload=None, preserve_before=None):
        """Replace complete buckets only. Keep earlier data and times on failed reads."""
        now = timestamp()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT attempted FROM observations WHERE scope=? AND bucket=?",
                               (scope, bucket)).fetchone()
            if prior and prior["attempted"] > started:
                return
            db.execute("""
                INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope,bucket) DO UPDATE SET
                    attempted=excluded.attempted, seen=COALESCE(excluded.seen,seen),
                    error=excluded.error, payload=COALESCE(excluded.payload,payload)
                """, (scope, bucket, started, now if not error else None, error,
                      encode(payload) if payload is not None else None))
            if rows is None:
                return
            old = {r["id"]: r for r in db.execute("SELECT * FROM items WHERE scope=? AND bucket=?", (scope, bucket))}
            for item_id, row in {row["id"]: row for row in rows}.items():
                previous = old.pop(item_id, None)
                content = encode(row)
                change = ("created" if previous is None else "restored" if previous["deleted_at"]
                          else "updated" if previous["payload"] != content else None)
                updated = now if change else previous["updated_at"]
                db.execute("""
                    INSERT OR REPLACE INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                    """, (scope, item_id, bucket, row["source"], row["kind"], row.get("course_id"),
                          row.get("due_at"), content, now, updated))
                if change:
                    self._change(db, scope, row, change, now)
            for previous in old.values():
                if previous["deleted_at"] or (preserve_before and previous["due"] and previous["due"] < preserve_before):
                    continue
                db.execute("UPDATE items SET deleted_at=?, updated_at=? WHERE scope=? AND id=?",
                           (now, now, scope, previous["id"]))
                self._change(db, scope, dict(json.loads(previous["payload"]), deleted_at=now), "deleted", now)

    @staticmethod
    def _change(db, scope, row, change, at):
        data = {k: row[k] for k in ("id", "source", "kind", "title", "course_id", "course_name", "url",
                                    "due_at", "deleted_at") if k in row}
        data["item_id"] = data.pop("id")
        db.execute("INSERT INTO changes VALUES (?, ?, ?)", (scope, at, encode(dict(data, change=change, at=at))))

    @staticmethod
    def _item(row):
        item = dict(json.loads(row["payload"]), last_seen=row["last_seen"],
                    updated_at=row["updated_at"], deleted_at=row["deleted_at"])
        if observation := row["submission_state"]:
            item["data"].update(json.loads(observation))
        return item

    # A live submission observation supplements the assignment metadata without
    # replacing the assignment snapshot during concurrent syncs.
    ITEM_SELECT = """
        SELECT items.*, (SELECT payload FROM observations
           WHERE observations.scope=items.scope
             AND bucket=items.course || '/submissions-' || items.id
             AND items.kind='assignment') AS submission_state
        FROM items
    """

    def observations(self, scope):
        with self.connect() as db:
            return {r["bucket"]: dict(r) for r in db.execute(
                "SELECT bucket, attempted, seen, error, payload FROM observations WHERE scope=?", (scope,))}

    def get(self, scope, item_id):
        with self.connect() as db:
            row = db.execute(self.ITEM_SELECT + " WHERE scope=? AND id=?", (scope, item_id)).fetchone()
            return self._item(row) if row else None

    def course_ids(self, scope):
        with self.connect() as db:
            return {row["course"] for row in db.execute(
                "SELECT course FROM items WHERE scope=? AND bucket='courses' AND deleted_at IS NULL", (scope,))}

    def counts(self, scope):
        with self.connect() as db:
            return dict(db.execute("""
                SELECT kind, COUNT(*) FROM items WHERE scope=? AND deleted_at IS NULL GROUP BY kind
                """, (scope,)))

    def select(self, scopes, *, kind=None, course_id=None, q=None, match=None, limit=50, offset=0,
               days=None, overdue_days=0, parent=None):
        if not scopes:
            return []
        where = [f"scope IN ({','.join('?' for _ in scopes)})", "deleted_at IS NULL"]
        args = list(scopes)
        for field, value in (("kind", kind), ("course", course_id),
                             ("json_extract(payload,'$.data.parent_item_id')", parent)):
            if value is not None:
                where.append(f"{field} = ?")
                args.append(value)
        if q is not None:
            if match == "literal":
                q = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("(json_extract(payload,'$.title') LIKE ? ESCAPE '\\' OR "
                         "json_extract(payload,'$.body') LIKE ? ESCAPE '\\')")
            args.extend([f"%{q}%"] * 2)
        order = "COALESCE(json_extract(payload,'$.occurred_at'), updated_at) DESC, id"
        if days is not None:
            now = datetime.now(UTC)
            end = now + timedelta(days=days)
            where.extend(["due BETWEEN ? AND ?", "kind IN ('assignment','quiz','content','event')",
                          "NOT EXISTS (SELECT 1 FROM observations WHERE observations.scope=items.scope "
                          "AND observations.bucket=items.bucket AND observations.error='inactive_course')",
                          "NOT EXISTS (SELECT 1 FROM observations WHERE observations.scope=items.scope "
                          "AND observations.bucket='courses' AND "
                          "json_type(observations.payload, '$.active_course_ids')='array' AND NOT EXISTS "
                          "(SELECT 1 FROM json_each(observations.payload, '$.active_course_ids') "
                          "WHERE value=items.course))"])
            args.extend([timestamp(now - timedelta(days=overdue_days)), timestamp(end)])
            order = "due, id"
        with self.connect() as db:
            return [self._item(row) for row in db.execute(
                self.ITEM_SELECT + f" WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?",
                (*args, limit, offset))]

    def changes(self, scopes, since, limit, offset):
        if not scopes:
            return []
        # The shared MCP endpoint passes second-resolution UTC strings.
        since = timestamp(datetime.fromisoformat(since))
        with self.connect() as db:
            return [json.loads(row["payload"]) for row in db.execute(
                f"SELECT payload FROM changes WHERE scope IN ({','.join('?' for _ in scopes)}) "
                "AND at>=? ORDER BY at DESC, rowid DESC LIMIT ? OFFSET ?", (*scopes, since, limit, offset))]
