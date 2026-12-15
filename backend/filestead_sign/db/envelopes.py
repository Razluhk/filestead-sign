"""Envelope CRUD and audit trail helpers (shared by API routes and tests)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def create_envelope(conn: sqlite3.Connection, title: str, actor: str) -> dict[str, Any]:
    cur = conn.execute("INSERT INTO envelope (title, created_by) VALUES (?, ?)", (title, actor))
    envelope_id = cur.lastrowid
    add_audit_event(conn, envelope_id, actor, "envelope.created", {"title": title})
    conn.commit()
    envelope = get_envelope(conn, envelope_id)
    assert envelope is not None
    return envelope


def get_envelope(conn: sqlite3.Connection, envelope_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM envelope WHERE id = ?", (envelope_id,)).fetchone()
    return dict(row) if row else None


def list_envelopes(conn: sqlite3.Connection, for_user: str | None = None) -> list[dict[str, Any]]:
    """List envelopes; with for_user only those owned by or involving the user."""
    if for_user is None:
        rows = conn.execute("SELECT * FROM envelope ORDER BY id DESC").fetchall()
    else:
        rows = conn.execute(
            """SELECT * FROM envelope
               WHERE created_by = ?
                  OR (
                      status != 'draft'
                      AND id IN (
                          SELECT envelope_id FROM signer
                          WHERE type = 'nc_user' AND nc_uid = ?
                      )
                  )
               ORDER BY id DESC""",
            (for_user, for_user),
        ).fetchall()
    return [dict(r) for r in rows]


def set_status(conn: sqlite3.Connection, envelope_id: int, status: str) -> None:
    conn.execute(
        "UPDATE envelope SET status = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
        (status, envelope_id),
    )


def set_status_if(
    conn: sqlite3.Connection, envelope_id: int, new_status: str, expected: str
) -> bool:
    """Compare-and-swap the envelope status. Does NOT commit. Returns True
    only if the envelope was still in `expected`. This is how sign, void and
    decline coordinate on one state machine: whoever's CAS commits first
    wins, the losers no-op instead of overwriting."""
    cur = conn.execute(
        "UPDATE envelope SET status = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') "
        "WHERE id = ? AND status = ?",
        (new_status, envelope_id, expected),
    )
    return cur.rowcount == 1


def add_audit_event(
    conn: sqlite3.Connection,
    envelope_id: int,
    actor: str,
    action: str,
    meta: dict[str, Any] | None = None,
) -> None:
    """Append an audit record and mark the envelope as recently changed.

    The caller owns the transaction/commit. Retention uses ``updated_at`` as
    its activity clock, so every audited business mutation must refresh it.
    """
    conn.execute(
        "INSERT INTO audit_event (envelope_id, actor, action, meta_json) VALUES (?, ?, ?, ?)",
        (envelope_id, actor, action, json.dumps(meta) if meta else None),
    )
    conn.execute(
        "UPDATE envelope SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
        (envelope_id,),
    )
