"""Signer rows for an envelope."""

from __future__ import annotations

import datetime
import secrets
import sqlite3
from typing import Any

from filestead_sign.db.envelopes import add_audit_event


def add_signer(
    conn: sqlite3.Connection,
    envelope_id: int,
    signer_type: str,
    display_name: str,
    actor: str,
    order_index: int = 0,
    nc_uid: str | None = None,
    email: str | None = None,
) -> dict[str, Any]:
    cur = conn.execute(
        """INSERT INTO signer (envelope_id, order_index, type, nc_uid, email, display_name)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (envelope_id, order_index, signer_type, nc_uid, email, display_name),
    )
    signer_id = cur.lastrowid
    add_audit_event(
        conn,
        envelope_id,
        actor,
        "signer.added",
        {"signer_id": signer_id, "type": signer_type},
    )
    conn.commit()
    signer = get_signer(conn, signer_id)
    assert signer is not None
    return signer


def get_signer(conn: sqlite3.Connection, signer_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM signer WHERE id = ?", (signer_id,)).fetchone()
    return dict(row) if row else None


def list_signers(conn: sqlite3.Connection, envelope_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM signer WHERE envelope_id = ? ORDER BY order_index, id",
        (envelope_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def set_status(conn: sqlite3.Connection, signer_id: int, status: str) -> None:
    conn.execute("UPDATE signer SET status = ? WHERE id = ?", (status, signer_id))


CLAIM_STALE_SECONDS = 300


def claim_for_signing(conn: sqlite3.Connection, signer_id: int) -> str | None:
    """Atomically reserve a signing task. Returns a claim token on success.

    A signing pass does slow I/O (download, sign, upload) before it can
    update the status, so the status check alone cannot prevent a double
    signature from two near-simultaneous requests. This conditional UPDATE
    is the serialization point: only the request whose UPDATE affected a row
    proceeds, and it receives a random token. A claim older than
    CLAIM_STALE_SECONDS is considered abandoned and may be taken over - the
    token is what stops the older, slow request from then releasing or
    finalizing the newer holder's claim.
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_iso = (now - datetime.timedelta(seconds=CLAIM_STALE_SECONDS)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    token = secrets.token_hex(16)
    cur = conn.execute(
        """UPDATE signer SET claimed_at = ?, claim_token = ?
           WHERE id = ? AND status != 'signed'
             AND (claimed_at IS NULL OR claimed_at < ?)""",
        (now_iso, token, signer_id, stale_iso),
    )
    conn.commit()
    return token if cur.rowcount == 1 else None


def release_claim(conn: sqlite3.Connection, signer_id: int, token: str) -> None:
    """Release a claim after a failed pass - only if this request still owns
    it (token match), so a taken-over claim is left for its new holder."""
    conn.execute(
        "UPDATE signer SET claimed_at = NULL, claim_token = NULL WHERE id = ? AND claim_token = ?",
        (signer_id, token),
    )
    conn.commit()


def mark_signed_if_current(conn: sqlite3.Connection, signer: dict[str, Any], token: str) -> bool:
    """Compare-and-swap the signer to 'signed'. Does NOT commit.

    Succeeds only if this request still holds the claim (token), the signer
    is not already signed, the envelope is still 'out', and this signer is
    the current one in the queue. A concurrent void/decline (envelope no
    longer 'out') or a parallel finalize makes this a no-op, which the
    caller turns into a 409 - so a completed signature can never silently
    overwrite a void/decline.
    """
    cur = conn.execute(
        """UPDATE signer SET status = 'signed', claimed_at = NULL, claim_token = NULL
           WHERE id = ? AND claim_token = ? AND status != 'signed'
             AND envelope_id IN (SELECT id FROM envelope WHERE id = ? AND status = 'out')
             AND NOT EXISTS (
                 SELECT 1 FROM signer p
                 WHERE p.envelope_id = ? AND p.status != 'signed'
                   AND (p.order_index < ? OR (p.order_index = ? AND p.id < ?)))""",
        (
            signer["id"],
            token,
            signer["envelope_id"],
            signer["envelope_id"],
            signer["order_index"],
            signer["order_index"],
            signer["id"],
        ),
    )
    return cur.rowcount == 1


def set_token(conn: sqlite3.Connection, signer_id: int, token_hash: str, expires_at: str) -> None:
    conn.execute(
        """UPDATE signer
           SET token_hash = ?, token_expires_at = ?,
               email_verified_at = NULL, verification_code_hash = NULL,
               verification_code_expires_at = NULL, verification_code_sent_at = NULL,
               verification_attempts = 0
           WHERE id = ?""",
        (token_hash, expires_at, signer_id),
    )


def replace_token_if_current_and_out(
    conn: sqlite3.Connection,
    signer_id: int,
    expected_token_hash: str | None,
    token_hash: str,
    expires_at: str,
) -> bool:
    """Rotate one token only for the current, idle signing task.

    Links for later signers are deliberately replaced when their turn starts.
    Mailing one early would therefore publish a credential that is guaranteed
    to become stale before it can be used. A task already claimed for signing
    has the same problem: its replacement link would race a completion that
    immediately revokes it.
    """
    result = conn.execute(
        """UPDATE signer
           SET token_hash = ?, token_expires_at = ?,
               email_verified_at = NULL, verification_code_hash = NULL,
               verification_code_expires_at = NULL, verification_code_sent_at = NULL,
               verification_attempts = 0
           WHERE id = ? AND token_hash IS ? AND status = 'notified'
             AND claimed_at IS NULL
             AND envelope_id IN (
                 SELECT id FROM envelope WHERE status = 'out'
             )
             AND NOT EXISTS (
                 SELECT 1 FROM signer p
                 WHERE p.envelope_id = signer.envelope_id
                   AND p.status != 'signed'
                   AND (
                       p.order_index < signer.order_index
                       OR (p.order_index = signer.order_index AND p.id < signer.id)
                   )
             )""",
        (token_hash, expires_at, signer_id, expected_token_hash),
    )
    return result.rowcount == 1


def revoke_token(conn: sqlite3.Connection, signer_id: int) -> None:
    """Revoke one public signing credential without committing.

    The caller owns the transaction so revocation can land atomically with a
    signature or state transition.
    """
    conn.execute(
        """UPDATE signer
           SET token_hash = NULL, token_expires_at = NULL,
               verification_code_hash = NULL, verification_code_expires_at = NULL
           WHERE id = ?""",
        (signer_id,),
    )


def revoke_external_tokens(conn: sqlite3.Connection, envelope_id: int) -> None:
    """Revoke every external credential for an envelope without committing."""
    conn.execute(
        """UPDATE signer
           SET token_hash = NULL, token_expires_at = NULL,
               verification_code_hash = NULL, verification_code_expires_at = NULL
           WHERE envelope_id = ? AND type = 'external'""",
        (envelope_id,),
    )


def set_receipt_token(
    conn: sqlite3.Connection, signer_id: int, token_hash: str, expires_at: str
) -> None:
    """Store a hashed, read-only post-signing receipt credential."""
    conn.execute(
        "UPDATE signer SET receipt_token_hash = ?, receipt_expires_at = ? WHERE id = ?",
        (token_hash, expires_at, signer_id),
    )


def revoke_receipt_token(conn: sqlite3.Connection, signer_id: int) -> None:
    conn.execute(
        """UPDATE signer
           SET receipt_token_hash = NULL, receipt_expires_at = NULL,
               completion_token_hash = NULL, completion_token_expires_at = NULL
           WHERE id = ?""",
        (signer_id,),
    )


def find_by_receipt_token_hash(
    conn: sqlite3.Connection, token_hash: str
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM signer WHERE receipt_token_hash = ?", (token_hash,)
    ).fetchone()
    return dict(row) if row else None


def set_completion_token(
    conn: sqlite3.Connection, signer_id: int, token_hash: str, expires_at: str
) -> None:
    conn.execute(
        """UPDATE signer SET completion_token_hash = ?, completion_token_expires_at = ?
           WHERE id = ?""",
        (token_hash, expires_at, signer_id),
    )


def find_by_receipt_or_completion_token_hash(
    conn: sqlite3.Connection, token_hash: str
) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT * FROM signer
           WHERE receipt_token_hash = ? OR completion_token_hash = ?""",
        (token_hash, token_hash),
    ).fetchone()
    return dict(row) if row else None


def reserve_verification_code(
    conn: sqlite3.Connection,
    signer_id: int,
    expected_token_hash: str,
    code_hash: str,
    expires_at: str,
    sent_at: str,
    cooldown_cutoff: str,
) -> bool:
    """Store one OTP only for the unchanged live signing credential.

    Token rotation and envelope termination revoke a public request. Binding
    the reservation to that same state prevents a stale request from storing
    and mailing a code derived from an obsolete token after either transition.
    """
    result = conn.execute(
        """UPDATE signer
           SET verification_code_hash = ?, verification_code_expires_at = ?,
               verification_code_sent_at = ?, verification_attempts = 0
           WHERE id = ? AND token_hash = ? AND token_expires_at >= ?
             AND status != 'signed'
             AND envelope_id IN (SELECT id FROM envelope WHERE status = 'out')
             AND (
                 verification_code_sent_at IS NULL
                 OR verification_code_sent_at <= ?
             )""",
        (
            code_hash,
            expires_at,
            sent_at,
            signer_id,
            expected_token_hash,
            sent_at,
            cooldown_cutoff,
        ),
    )
    return result.rowcount == 1


def clear_verification_code_if_current(
    conn: sqlite3.Connection,
    signer_id: int,
    code_hash: str,
    expires_at: str,
) -> bool:
    result = conn.execute(
        """UPDATE signer
           SET verification_code_hash = NULL, verification_code_expires_at = NULL,
               verification_code_sent_at = NULL, verification_attempts = 0
           WHERE id = ? AND verification_code_hash = ?
             AND verification_code_expires_at = ?""",
        (signer_id, code_hash, expires_at),
    )
    return result.rowcount == 1


def record_failed_verification_attempt_if_current(
    conn: sqlite3.Connection,
    signer_id: int,
    code_hash: str,
    expires_at: str,
    now_iso: str,
    max_attempts: int,
) -> int | None:
    result = conn.execute(
        """UPDATE signer SET verification_attempts = verification_attempts + 1
           WHERE id = ? AND verification_code_hash = ?
             AND verification_code_expires_at = ?
             AND verification_code_expires_at >= ?""",
        (signer_id, code_hash, expires_at, now_iso),
    )
    if result.rowcount != 1:
        return None
    attempts = int(
        conn.execute(
            "SELECT verification_attempts FROM signer WHERE id = ?", (signer_id,)
        ).fetchone()[0]
    )
    if attempts >= max_attempts:
        clear_verification_code_if_current(conn, signer_id, code_hash, expires_at)
    return attempts


def verify_email_and_replace_token_if_code_current(
    conn: sqlite3.Connection,
    signer_id: int,
    code_hash: str,
    expires_at: str,
    expected_token_hash: str,
    new_token_hash: str,
    verified_at: str,
) -> bool:
    result = conn.execute(
        """UPDATE signer
           SET email_verified_at = ?, token_hash = ?, verification_code_hash = NULL,
               verification_code_expires_at = NULL, verification_code_sent_at = NULL,
               verification_attempts = 0
           WHERE id = ? AND verification_code_hash = ?
             AND verification_code_expires_at = ?
             AND verification_code_expires_at >= ?
             AND token_hash = ? AND token_expires_at >= ?""",
        (
            verified_at,
            new_token_hash,
            signer_id,
            code_hash,
            expires_at,
            verified_at,
            expected_token_hash,
            verified_at,
        ),
    )
    return result.rowcount == 1


def record_mail_status(
    conn: sqlite3.Connection,
    signer_id: int,
    *,
    kind: str,
    status: str,
    at: str,
) -> None:
    sent_column = {
        "invitation": "invite_sent_at",
        "reminder": "reminder_sent_at",
        "completion": "completion_sent_at",
    }.get(kind)
    conn.execute(
        """UPDATE signer SET last_mail_kind = ?, last_mail_status = ?, last_mail_at = ?
           WHERE id = ?""",
        (kind, status, at, signer_id),
    )
    if sent_column and status == "sent":
        conn.execute(
            f"UPDATE signer SET {sent_column} = ? WHERE id = ?",
            (at, signer_id),
        )


def find_by_token_hash(conn: sqlite3.Connection, token_hash: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM signer WHERE token_hash = ?", (token_hash,)).fetchone()
    return dict(row) if row else None


def is_signers_turn(conn: sqlite3.Connection, signer: dict[str, Any]) -> bool:
    """Sequential flow: it is this signer's turn when nobody with a lower
    order_index (ties broken by id) is still unsigned."""
    row = conn.execute(
        """SELECT COUNT(*) FROM signer
           WHERE envelope_id = ? AND status != 'signed'
             AND (order_index < ? OR (order_index = ? AND id < ?))""",
        (signer["envelope_id"], signer["order_index"], signer["order_index"], signer["id"]),
    ).fetchone()
    return row[0] == 0


def next_pending_signer(conn: sqlite3.Connection, envelope_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT * FROM signer WHERE envelope_id = ? AND status != 'signed'
           ORDER BY order_index, id LIMIT 1""",
        (envelope_id,),
    ).fetchone()
    return dict(row) if row else None


def delete_signer(conn: sqlite3.Connection, signer_id: int, actor: str) -> bool:
    signer = get_signer(conn, signer_id)
    if signer is None:
        return False
    conn.execute("DELETE FROM signer WHERE id = ?", (signer_id,))
    add_audit_event(
        conn,
        signer["envelope_id"],
        actor,
        "signer.removed",
        {"signer_id": signer_id, "type": signer["type"]},
    )
    conn.commit()
    return True
