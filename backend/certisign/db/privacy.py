"""Privacy-safe exports of an envelope and its evidence.

The export is assembled from explicit field lists instead of exposing raw
database rows. This keeps signing tokens and transient claim data out of the
manifest, including when they occur in legacy audit metadata.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any


_FORBIDDEN_KEYS = {
    "token_hash",
    "token_expires_at",
    "claimed_at",
    "claim_token",
    "receipt_token_hash",
    "receipt_expires_at",
    "completion_token_hash",
    "completion_token_expires_at",
    "verification_code_hash",
    "verification_code_expires_at",
    "verification_code_sent_at",
    "verification_attempts",
}


def _sanitize_json(value: Any) -> Any:
    """Recursively remove technical secret keys from JSON-compatible data."""
    if isinstance(value, dict):
        return {
            str(key): _sanitize_json(item)
            for key, item in value.items()
            if str(key).casefold() not in _FORBIDDEN_KEYS
        }
    if isinstance(value, list):
        return [_sanitize_json(item) for item in value]
    return value


def _parse_audit_meta(raw: str | None) -> Any:
    if raw is None:
        return None
    try:
        return _sanitize_json(json.loads(raw))
    except (json.JSONDecodeError, TypeError):
        # A malformed legacy row must not make the complete export unavailable,
        # but returning the raw value could re-expose a legacy token or claim.
        return {"unparsed": True}


def build_envelope_export(conn: sqlite3.Connection, envelope_id: int) -> dict[str, Any] | None:
    """Return a strictly whitelisted, JSON-serializable envelope manifest."""
    envelope_row = conn.execute(
        """SELECT id, title, status, created_by, created_at, updated_at
           FROM envelope WHERE id = ?""",
        (envelope_id,),
    ).fetchone()
    if envelope_row is None:
        return None

    envelope = {
        "id": envelope_row["id"],
        "title": envelope_row["title"],
        "status": envelope_row["status"],
        "created_by": envelope_row["created_by"],
        "created_at": envelope_row["created_at"],
        "updated_at": envelope_row["updated_at"],
    }

    documents: list[dict[str, Any]] = []
    document_rows = conn.execute(
        """SELECT id, envelope_id, nc_file_id, original_path, signed_path,
                  page_count, sha256_original, sha256_signed, page_sizes
           FROM document WHERE envelope_id = ? ORDER BY id""",
        (envelope_id,),
    ).fetchall()
    for row in document_rows:
        field_rows = conn.execute(
            """SELECT id, document_id, signer_id, page, x, y, w, h, kind, required
               FROM field WHERE document_id = ? ORDER BY page, id""",
            (row["id"],),
        ).fetchall()
        fields = [
            {
                "id": field["id"],
                "document_id": field["document_id"],
                "signer_id": field["signer_id"],
                "page": field["page"],
                "x": field["x"],
                "y": field["y"],
                "w": field["w"],
                "h": field["h"],
                "kind": field["kind"],
                "required": field["required"],
            }
            for field in field_rows
        ]
        documents.append(
            {
                "id": row["id"],
                "envelope_id": row["envelope_id"],
                "nc_file_id": row["nc_file_id"],
                "original_path": row["original_path"],
                "signed_path": row["signed_path"],
                "page_count": row["page_count"],
                "sha256_original": row["sha256_original"],
                "sha256_signed": row["sha256_signed"],
                "page_sizes": json.loads(row["page_sizes"]) if row["page_sizes"] else None,
                "fields": fields,
            }
        )

    signer_rows = conn.execute(
        """SELECT id, envelope_id, order_index, type, nc_uid, email,
                  display_name, status
           FROM signer
           WHERE envelope_id = ?
           ORDER BY order_index, id""",
        (envelope_id,),
    ).fetchall()
    signers = [
        {
            "id": row["id"],
            "envelope_id": row["envelope_id"],
            "order_index": row["order_index"],
            "type": row["type"],
            "nc_uid": row["nc_uid"],
            "email": row["email"],
            "display_name": row["display_name"],
            "status": row["status"],
        }
        for row in signer_rows
    ]

    signature_rows = conn.execute(
        """SELECT sg.id, sg.signer_id, sg.signed_at, sg.ip, sg.user_agent,
                  sg.appearance, sg.typed_style, sg.cert_fingerprint
           FROM signature sg
           JOIN signer s ON s.id = sg.signer_id
           WHERE s.envelope_id = ?
           ORDER BY sg.signed_at, sg.id""",
        (envelope_id,),
    ).fetchall()
    signatures = [
        {
            "id": row["id"],
            "signer_id": row["signer_id"],
            "signed_at": row["signed_at"],
            "ip": row["ip"],
            "user_agent": row["user_agent"],
            "appearance": row["appearance"],
            "typed_style": row["typed_style"],
            "cert_fingerprint": row["cert_fingerprint"],
        }
        for row in signature_rows
    ]

    audit_rows = conn.execute(
        """SELECT id, envelope_id, actor, action, at, meta_json
           FROM audit_event
           WHERE envelope_id = ?
           ORDER BY at, id""",
        (envelope_id,),
    ).fetchall()
    audit = [
        {
            "id": row["id"],
            "envelope_id": row["envelope_id"],
            "actor": row["actor"],
            "action": row["action"],
            "at": row["at"],
            "meta": _parse_audit_meta(row["meta_json"]),
        }
        for row in audit_rows
    ]

    return {
        "envelope": envelope,
        "documents": documents,
        "signers": signers,
        "signatures": signatures,
        "audit": audit,
    }
