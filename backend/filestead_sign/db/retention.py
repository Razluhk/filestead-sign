"""Owner-scoped retention policy, preview and deletion ledger."""

from __future__ import annotations

import datetime
import json
import sqlite3
from typing import Any

DEFAULT_DRAFT_DAYS = 30
DEFAULT_TERMINAL_DAYS = 365
DEFAULT_LEDGER_DAYS = 365
TERMINAL_STATUSES = ("done", "declined", "void")


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _db_time(value: datetime.datetime) -> str:
    return value.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def get_policy(conn: sqlite3.Connection, owner: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM retention_policy WHERE owner = ?", (owner,)).fetchone()
    if row is None:
        conn.execute(
            """INSERT INTO retention_policy
               (owner, draft_days, terminal_days, ledger_days, auto_purge, delete_files)
               VALUES (?, ?, ?, ?, 0, 1)""",
            (owner, DEFAULT_DRAFT_DAYS, DEFAULT_TERMINAL_DAYS, DEFAULT_LEDGER_DAYS),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM retention_policy WHERE owner = ?", (owner,)).fetchone()
    assert row is not None
    policy = dict(row)
    policy["auto_purge"] = bool(policy["auto_purge"])
    policy["delete_files"] = bool(policy["delete_files"])
    return policy


def set_policy(
    conn: sqlite3.Connection,
    owner: str,
    *,
    draft_days: int,
    terminal_days: int,
    ledger_days: int,
    auto_purge: bool,
    delete_files: bool,
) -> dict[str, Any]:
    conn.execute(
        """INSERT INTO retention_policy
           (owner, draft_days, terminal_days, ledger_days, auto_purge, delete_files)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(owner) DO UPDATE SET
               draft_days = excluded.draft_days,
               terminal_days = excluded.terminal_days,
               ledger_days = excluded.ledger_days,
               auto_purge = excluded.auto_purge,
               delete_files = excluded.delete_files,
               updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')""",
        (
            owner,
            draft_days,
            terminal_days,
            ledger_days,
            int(auto_purge),
            int(delete_files),
        ),
    )
    conn.commit()
    return get_policy(conn, owner)


def set_hold(
    conn: sqlite3.Connection,
    envelope_id: int,
    owner: str,
    *,
    enabled: bool,
) -> bool:
    result = conn.execute(
        """UPDATE envelope
           SET retention_hold = ?
           WHERE id = ? AND created_by = ?""",
        (int(enabled), envelope_id, owner),
    )
    return result.rowcount == 1


def list_candidates(
    conn: sqlite3.Connection,
    owner: str,
    policy: dict[str, Any] | None = None,
    *,
    now: datetime.datetime | None = None,
) -> list[dict[str, Any]]:
    policy = policy or get_policy(conn, owner)
    now = now or _utc_now()
    draft_cutoff = _db_time(now - datetime.timedelta(days=policy["draft_days"]))
    terminal_cutoff = _db_time(now - datetime.timedelta(days=policy["terminal_days"]))
    rows = conn.execute(
        """SELECT e.id, e.title, e.status, e.updated_at,
                  COUNT(DISTINCT d.id) AS document_count,
                  COUNT(DISTINCT CASE WHEN d.original_path IS NOT NULL THEN d.original_path END)
                  + COUNT(DISTINCT CASE WHEN d.signed_path IS NOT NULL THEN d.signed_path END)
                    AS file_count
           FROM envelope e
           LEFT JOIN document d ON d.envelope_id = e.id
           WHERE e.created_by = ?
             AND e.retention_hold = 0
             AND (
                 (e.status = 'draft' AND e.updated_at < ?)
                 OR
                 (e.status IN ('done','declined','void') AND e.updated_at < ?)
             )
           GROUP BY e.id
           ORDER BY e.updated_at ASC, e.id ASC""",
        (owner, draft_cutoff, terminal_cutoff),
    ).fetchall()
    return [dict(row) for row in rows]


def list_events(conn: sqlite3.Connection, owner: str, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT id, envelope_id, envelope_status, trigger, result,
                  file_disposition, file_count, error_code, kept_paths, at
           FROM retention_event
           WHERE owner = ?
           ORDER BY id DESC
           LIMIT ?""",
        (owner, limit),
    ).fetchall()
    events = []
    for row in rows:
        event = dict(row)
        raw = event.pop("kept_paths", None)
        event["kept_paths"] = json.loads(raw) if raw else []
        events.append(event)
    return events


def add_event(
    conn: sqlite3.Connection,
    *,
    owner: str,
    envelope_id: int,
    envelope_status: str,
    trigger: str,
    result: str,
    file_disposition: str,
    file_count: int,
    error_code: str | None = None,
    kept_paths: list[str] | None = None,
) -> None:
    conn.execute(
        """INSERT INTO retention_event
           (owner, envelope_id, envelope_status, trigger, result,
            file_disposition, file_count, error_code, kept_paths)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            owner,
            envelope_id,
            envelope_status,
            trigger,
            result,
            file_disposition,
            file_count,
            error_code,
            json.dumps(kept_paths) if kept_paths else None,
        ),
    )


def mark_run(conn: sqlite3.Connection, owner: str) -> None:
    policy = get_policy(conn, owner)
    cutoff = _db_time(_utc_now() - datetime.timedelta(days=policy["ledger_days"]))
    # A non-empty kept_paths value is not merely historical audit data. It is
    # the only durable locator for files left behind after the envelope rows
    # were deleted, so age-based pruning must not orphan those files.
    conn.execute(
        """DELETE FROM retention_event
           WHERE owner = ? AND at < ?
             AND (file_disposition != 'kept' OR kept_paths IS NULL)""",
        (owner, cutoff),
    )
    conn.execute(
        """UPDATE retention_policy
           SET last_run_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
           WHERE owner = ?""",
        (owner,),
    )
    conn.commit()
