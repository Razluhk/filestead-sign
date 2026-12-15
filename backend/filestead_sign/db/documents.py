"""Document rows: metadata lives here, file bytes live in Nextcloud files."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from filestead_sign.db.envelopes import add_audit_event


def _parse(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    doc = dict(row)
    doc["page_sizes"] = json.loads(doc["page_sizes"]) if doc.get("page_sizes") else None
    return doc


def create_document(
    conn: sqlite3.Connection,
    envelope_id: int,
    original_path: str,
    sha256: str,
    page_count: int,
    page_sizes: list[list[float]],
    actor: str,
    nc_file_id: int | None = None,
) -> dict[str, Any]:
    try:
        cur = conn.execute(
            """INSERT INTO document
               (envelope_id, nc_file_id, original_path, page_count, sha256_original, page_sizes)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (envelope_id, nc_file_id, original_path, page_count, sha256, json.dumps(page_sizes)),
        )
        document_id = cur.lastrowid
        add_audit_event(
            conn,
            envelope_id,
            actor,
            "document.uploaded",
            {"document_id": document_id, "path": original_path, "sha256": sha256},
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    doc = get_document(conn, document_id)
    assert doc is not None
    return doc


def get_document(conn: sqlite3.Connection, document_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM document WHERE id = ?", (document_id,)).fetchone()
    return _parse(row)


def set_signed(
    conn: sqlite3.Connection, document_id: int, signed_path: str, sha256_signed: str
) -> None:
    conn.execute(
        "UPDATE document SET signed_path = ?, sha256_signed = ? WHERE id = ?",
        (signed_path, sha256_signed, document_id),
    )


def list_documents(conn: sqlite3.Connection, envelope_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM document WHERE envelope_id = ? ORDER BY id", (envelope_id,)
    ).fetchall()
    return [_parse(r) for r in rows]  # type: ignore[misc]
