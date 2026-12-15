"""Field rows for a document.

Coordinate convention (docs/ARCHITECTURE.md): PDF points, origin bottom-left,
`page` is the 0-based page index. The frontend converts from the editor's
top-left pixel space using the document's page_sizes.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from filestead_sign.db.envelopes import add_audit_event


def replace_fields(
    conn: sqlite3.Connection,
    document_id: int,
    envelope_id: int,
    fields: list[dict[str, Any]],
    actor: str,
) -> list[dict[str, Any]]:
    """Bulk-replace all fields of a document (the editor saves atomically)."""
    conn.execute("DELETE FROM field WHERE document_id = ?", (document_id,))
    conn.executemany(
        """INSERT INTO field (document_id, signer_id, page, x, y, w, h, kind, required)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                document_id,
                f.get("signer_id"),
                f["page"],
                f["x"],
                f["y"],
                f["w"],
                f["h"],
                f.get("kind", "signature"),
                1 if f.get("required", True) else 0,
            )
            for f in fields
        ],
    )
    add_audit_event(
        conn,
        envelope_id,
        actor,
        "fields.replaced",
        {"document_id": document_id, "count": len(fields)},
    )
    conn.commit()
    return list_fields(conn, document_id)


def list_fields(conn: sqlite3.Connection, document_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM field WHERE document_id = ? ORDER BY page, id", (document_id,)
    ).fetchall()
    return [dict(r) for r in rows]
