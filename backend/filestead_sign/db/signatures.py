"""Signature evidence rows (one per completed signer pass)."""
from __future__ import annotations

import sqlite3
from typing import Any


def create_signature(
    conn: sqlite3.Connection,
    signer_id: int,
    ip: str | None,
    user_agent: str | None,
    appearance: str,
    cert_fingerprint: str,
    typed_style: str | None = None,
) -> dict[str, Any]:
    cur = conn.execute(
        """INSERT INTO signature
             (signer_id, signed_at, ip, user_agent, appearance, cert_fingerprint, typed_style)
           VALUES (?, strftime('%Y-%m-%dT%H:%M:%fZ','now'), ?, ?, ?, ?, ?)""",
        (signer_id, ip, user_agent, appearance, cert_fingerprint, typed_style),
    )
    row = conn.execute(
        "SELECT * FROM signature WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return dict(row)
