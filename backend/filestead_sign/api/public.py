"""Public signing endpoints for external signers (phase 4).

Reached through the AppAPI proxy route `s/*` declared with access_level
PUBLIC (0) - no Nextcloud session required. The token in the URL is the
sole credential: 256-bit random, stored only as sha256 hash, with expiry.
A simple per-client rate limit shields the token namespace.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import logging
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.datastructures import MutableHeaders

from filestead_sign import db
from filestead_sign import delivery
from filestead_sign.core import ca as core_ca
from filestead_sign.core import signing as core_signing
from filestead_sign.db import documents as doc_db
from filestead_sign.db import envelopes as env_db
from filestead_sign.db import fields as field_db
from filestead_sign.db import signers as signer_db

from . import (
    NO_STORE,
    DeclineRequest,
    SignRequest,
    _owner_files,
    execute_decline,
    execute_signing,
    verify_document_state,
)

logger = logging.getLogger(__name__)

RATE_LIMIT_PER_MINUTE = 30
GLOBAL_LIMIT_PER_MINUTE = 300
GLOBAL_BURST_PER_MINUTE = 30
MAX_TRACKED_CLIENTS = 10_000
PUBLIC_RESPONSE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "X-Content-Type-Options": "nosniff",
}


class PublicResponseHeadersMiddleware:
    """Attach privacy headers to every /s response, including HTTP errors."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == "/s" or path.startswith("/s/")):
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in PUBLIC_RESPONSE_HEADERS.items():
                    headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)


_BUCKETS: dict[str, list[float]] = {}
_GLOBAL: list[float] = []
# Sync FastAPI routes run in a threadpool, so the shared state below is
# touched concurrently; guard the whole check-and-update under one lock.
_LOCK = threading.Lock()


def _prune(now: float) -> None:
    """Drop expired timestamps AND empty client entries (caller holds _LOCK).

    Without removing the keys themselves the dict grows forever - one entry
    per distinct client address, which an attacker varying X-Forwarded-For
    controls directly.
    """
    for key in [k for k, v in _BUCKETS.items() if not v or now - v[-1] >= 60]:
        del _BUCKETS[key]


def rate_limit(request: Request) -> None:
    from . import _client_ip  # local import: avoids a circular import at module load

    key = _client_ip(request) or "unknown"
    now = time.monotonic()
    with _LOCK:
        _prune(now)

        # Per-client limit for fair use, plus a global ceiling: the client
        # key can be spoofed, and the global bucket makes spoofing pointless.
        _GLOBAL[:] = [t for t in _GLOBAL if now - t < 60]
        bucket = [t for t in _BUCKETS.get(key, []) if now - t < 60]

        if len(bucket) >= RATE_LIMIT_PER_MINUTE:
            raise HTTPException(status_code=429, detail="too many requests")

        table_full = key not in _BUCKETS and len(_BUCKETS) >= MAX_TRACKED_CLIENTS
        if len(_GLOBAL) >= GLOBAL_LIMIT_PER_MINUTE:
            # A flat global ceiling let a handful of heavy clients, each still
            # under its own limit, lock every external signer out of the whole
            # public route. Shed the heavy ones instead: once the ceiling is
            # reached, only clients above their fair share of it are refused,
            # so someone signing a single document still gets through.
            # Exception: a table full of distinct keys IS the spoofing flood
            # the global bucket exists for, and there the hard ceiling stands.
            fair_share = max(
                1,
                GLOBAL_LIMIT_PER_MINUTE // max(len(_BUCKETS), 1),
            )
            if (
                len(_GLOBAL) >= GLOBAL_LIMIT_PER_MINUTE + GLOBAL_BURST_PER_MINUTE
                or table_full
                or len(bucket) >= fair_share
            ):
                raise HTTPException(status_code=429, detail="too many requests")

        if table_full:
            # Table full despite pruning (flood of distinct keys): fall back
            # to the global bucket only, never grow without bound.
            _GLOBAL.append(now)
            return
        bucket.append(now)
        _BUCKETS[key] = bucket
        _GLOBAL.append(now)


router = APIRouter(prefix="/s", dependencies=[Depends(rate_limit)])
RECEIPT_TTL_DAYS = 7
CONSENT_VERSION = "electronic-signature-v1"
VERIFICATION_CODE_TTL_MINUTES = 10
VERIFICATION_CODE_COOLDOWN_SECONDS = 60
VERIFICATION_CODE_MAX_ATTEMPTS = 5


class PublicSignRequest(SignRequest):
    consent: Literal[True]


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    conn = db.connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()


def _resolve(conn: sqlite3.Connection, token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Token -> (envelope, signer). 404 unknown, 410 expired."""
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    signer = signer_db.find_by_token_hash(conn, token_hash)
    if signer is None or signer["type"] != "external":
        raise HTTPException(status_code=404, detail="unknown signing link")
    expires = signer.get("token_expires_at") or ""
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if not expires or expires < now_iso:
        raise HTTPException(status_code=410, detail="signing link expired")
    envelope = env_db.get_envelope(conn, signer["envelope_id"])
    if envelope is None:
        raise HTTPException(status_code=404, detail="unknown signing link")
    return envelope, signer


def _resolve_receipt(
    conn: sqlite3.Connection, token: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Receipt token -> completed signer and envelope."""
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    signer = signer_db.find_by_receipt_or_completion_token_hash(conn, token_hash)
    if signer is None or signer["type"] != "external" or signer["status"] != "signed":
        raise HTTPException(status_code=404, detail="unknown receipt link")
    is_browser_receipt = signer.get("receipt_token_hash") == token_hash
    expires = (
        signer.get("receipt_expires_at")
        if is_browser_receipt
        else signer.get("completion_token_expires_at")
    ) or ""
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if not expires or expires < now_iso:
        raise HTTPException(status_code=410, detail="receipt link expired")
    envelope = env_db.get_envelope(conn, signer["envelope_id"])
    if envelope is None:
        raise HTTPException(status_code=404, detail="unknown receipt link")
    signer["_resolved_receipt_expires_at"] = expires
    return envelope, signer


def _receipt_summary(
    conn: sqlite3.Connection, envelope: dict[str, Any], signer: dict[str, Any]
) -> dict[str, Any]:
    signature = conn.execute(
        """SELECT signed_at, appearance, cert_fingerprint
           FROM signature WHERE signer_id = ?""",
        (signer["id"],),
    ).fetchone()
    document = next(iter(doc_db.list_documents(conn, envelope["id"])), None)
    remaining = conn.execute(
        "SELECT COUNT(*) FROM signer WHERE envelope_id = ? AND status != 'signed'",
        (envelope["id"],),
    ).fetchone()[0]
    completed = envelope["status"] == "done"
    return {
        "title": envelope["title"],
        "owner": envelope["created_by"],
        "status": envelope["status"],
        "completed": completed,
        "remaining_signers": remaining,
        "display_name": signer["display_name"],
        "signed_at": signature["signed_at"] if signature else None,
        "appearance": signature["appearance"] if signature else None,
        "cert_fingerprint": signature["cert_fingerprint"] if signature else None,
        "signature_level": "SES",
        "receipt_expires_at": signer["_resolved_receipt_expires_at"],
        "final_document_available": bool(
            completed and document and document.get("signed_path")
        ),
    }


@router.get("/{token}/data")
def public_data(
    token: str,
    conn: sqlite3.Connection = Depends(get_db),
):
    envelope, signer = _resolve(conn, token)
    verified = bool(signer.get("email_verified_at"))
    turn_ready = (
        envelope["status"] == "out"
        and signer["status"] != "signed"
        and signer_db.is_signers_turn(conn, signer)
    )
    base = {
        "title": envelope["title"],
        "owner": envelope["created_by"],
        "status": envelope["status"],
        "signer_status": signer["status"],
        "display_name": signer["display_name"],
        "signer_id": signer["id"],
        "verification_required": True,
        "email_verified": verified,
        "masked_email": _mask_email(signer.get("email") or ""),
        "turn_ready": turn_ready,
    }
    if not verified:
        return {
            **base,
            "my_turn": False,
            "page_sizes": None,
            "fields": [],
        }
    documents = doc_db.list_documents(conn, envelope["id"])
    document = documents[0] if documents else None
    all_fields = field_db.list_fields(conn, document["id"]) if document else []
    return {
        **base,
        "my_turn": turn_ready,
        "page_sizes": document["page_sizes"] if document else None,
        "fields": all_fields,
    }


def _mask_email(email: str) -> str:
    if "@" not in email:
        return "hinterlegte E-Mail-Adresse"
    local, domain = email.rsplit("@", 1)
    visible = local[:1]
    return f"{visible}{'*' * max(3, len(local) - 1)}@{domain}"


def _require_email_verified(signer: dict[str, Any]) -> None:
    if not signer.get("email_verified_at"):
        raise HTTPException(status_code=403, detail="email verification required")


class VerificationCodeRequest(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


def _record_verification_mail(
    conn: sqlite3.Connection,
    envelope: dict[str, Any],
    signer: dict[str, Any],
    *,
    code_hash: str,
    expires_at: str,
    sent_at: str,
    status: str,
) -> None:
    """Persist bounded mail state without masking a successfully sent OTP."""
    try:
        signer_db.record_mail_status(
            conn,
            signer["id"],
            kind="verification",
            status=status,
            at=sent_at,
        )
        if status != "sent":
            signer_db.clear_verification_code_if_current(
                conn,
                signer["id"],
                code_hash,
                expires_at,
            )
        env_db.add_audit_event(
            conn,
            envelope["id"],
            "system",
            f"signer.verification_mail_{status}",
            {"signer_id": signer["id"]},
        )
        conn.commit()
    except Exception:  # noqa: BLE001 - delivery state is secondary bookkeeping
        try:
            conn.rollback()
        except sqlite3.Error:
            logger.warning("verification mail rollback failed", exc_info=True)
        logger.warning(
            "verification mail bookkeeping failed for signer %s",
            signer.get("id"),
            exc_info=True,
        )
        if status != "sent":
            try:
                signer_db.clear_verification_code_if_current(
                    conn,
                    signer["id"],
                    code_hash,
                    expires_at,
                )
                conn.commit()
            except sqlite3.Error:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    logger.warning("verification-code cleanup rollback failed", exc_info=True)
                logger.warning(
                    "failed verification-code cleanup for signer %s",
                    signer.get("id"),
                    exc_info=True,
                )


@router.post("/{token}/verification/request")
def request_verification_code(
    token: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    envelope, signer = _resolve(conn, token)
    if envelope["status"] != "out" or not signer_db.is_signers_turn(conn, signer):
        raise HTTPException(status_code=409, detail="not your turn yet")
    if signer.get("email_verified_at"):
        return {"status": "already_verified"}
    email = signer.get("email")
    if not email:
        raise HTTPException(status_code=409, detail="signer has no email address")
    now = datetime.datetime.now(datetime.timezone.utc)
    sent_at = signer.get("verification_code_sent_at")
    if sent_at:
        try:
            last = datetime.datetime.strptime(sent_at, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=datetime.timezone.utc
            )
        except ValueError:
            last = now - datetime.timedelta(days=1)
        retry_after = VERIFICATION_CODE_COOLDOWN_SECONDS - int((now - last).total_seconds())
        if retry_after > 0:
            raise HTTPException(
                status_code=429,
                detail="verification code requested too recently",
                headers={"Retry-After": str(retry_after)},
            )
    code = f"{secrets.randbelow(1_000_000):06d}"
    secret = delivery.ensure_otp_secret(request.app.state.db_path.parent)
    code_hash = delivery.hash_verification_code(
        secret,
        signer_id=signer["id"],
        token_hash=signer["token_hash"],
        code=code,
    )
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    expires_at = (
        now + datetime.timedelta(minutes=VERIFICATION_CODE_TTL_MINUTES)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    cooldown_cutoff = (
        now - datetime.timedelta(seconds=VERIFICATION_CODE_COOLDOWN_SECONDS)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not signer_db.reserve_verification_code(
        conn,
        signer["id"],
        signer["token_hash"],
        code_hash,
        expires_at,
        now_iso,
        cooldown_cutoff,
    ):
        conn.rollback()
        raise HTTPException(
            status_code=429,
            detail="verification code requested too recently",
            headers={"Retry-After": str(VERIFICATION_CODE_COOLDOWN_SECONDS)},
        )
    conn.commit()
    subject, body = delivery.verification_message(
        recipient_name=signer["display_name"],
        code=code,
        title=envelope["title"],
    )
    try:
        status = delivery.send_text_email(email, subject, body)
    except Exception:  # noqa: BLE001 - transports may expose vendor exceptions
        logger.warning("verification mail delivery failed", exc_info=True)
        status = "failed"
    _record_verification_mail(
        conn,
        envelope,
        signer,
        code_hash=code_hash,
        expires_at=expires_at,
        sent_at=now_iso,
        status=status,
    )
    if status != "sent":
        raise HTTPException(status_code=503, detail="email delivery unavailable")
    return {"status": "sent", "expires_at": expires_at}


@router.post("/{token}/verification/confirm")
def confirm_verification_code(
    token: str,
    payload: VerificationCodeRequest,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    envelope, signer = _resolve(conn, token)
    if signer.get("email_verified_at"):
        return {"status": "verified"}
    now = datetime.datetime.now(datetime.timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    expected = signer.get("verification_code_hash")
    expires_at = signer.get("verification_code_expires_at") or ""
    if not expected or expires_at < now_iso:
        if expected:
            signer_db.clear_verification_code_if_current(
                conn,
                signer["id"],
                expected,
                expires_at,
            )
        conn.commit()
        raise HTTPException(status_code=410, detail="verification code expired")
    secret = delivery.ensure_otp_secret(request.app.state.db_path.parent)
    supplied = delivery.hash_verification_code(
        secret,
        signer_id=signer["id"],
        token_hash=signer["token_hash"],
        code=payload.code,
    )
    if not hmac.compare_digest(expected, supplied):
        attempts = signer_db.record_failed_verification_attempt_if_current(
            conn,
            signer["id"],
            expected,
            expires_at,
            now_iso,
            VERIFICATION_CODE_MAX_ATTEMPTS,
        )
        if attempts is None:
            conn.rollback()
            raise HTTPException(status_code=409, detail="verification code changed")
        conn.commit()
        raise HTTPException(status_code=422, detail="invalid verification code")
    upgraded_token = secrets.token_urlsafe(32)
    upgraded_token_hash = hashlib.sha256(upgraded_token.encode()).hexdigest()
    if not signer_db.verify_email_and_replace_token_if_code_current(
        conn,
        signer["id"],
        expected,
        expires_at,
        signer["token_hash"],
        upgraded_token_hash,
        now_iso,
    ):
        conn.rollback()
        raise HTTPException(status_code=409, detail="verification code changed")
    env_db.add_audit_event(
        conn,
        envelope["id"],
        f"external-signer:{signer['id']}",
        "signer.email_verified",
        {"signer_id": signer["id"]},
    )
    conn.commit()
    return {
        "status": "verified",
        "path": f"/index.php/apps/app_api/proxy/filestead_sign/s/{upgraded_token}",
        "expires_at": signer["token_expires_at"],
    }


@router.get("/{token}/content")
def public_content(
    token: str,
    conn: sqlite3.Connection = Depends(get_db),
):
    envelope, signer = _resolve(conn, token)
    _require_email_verified(signer)
    documents = doc_db.list_documents(conn, envelope["id"])
    if not documents:
        raise HTTPException(status_code=404, detail="no document")
    document = documents[0]
    path = document.get("signed_path") or document["original_path"]
    data = _owner_files(envelope).files.download(path)
    verify_document_state(document, data)
    return Response(content=data, media_type="application/pdf", headers=NO_STORE)


@router.post("/{token}/sign")
def public_sign(
    token: str,
    payload: PublicSignRequest,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    envelope, signer = _resolve(conn, token)
    _require_email_verified(signer)
    receipt_token = secrets.token_urlsafe(32)
    receipt_hash = hashlib.sha256(receipt_token.encode()).hexdigest()
    receipt_expires_at = (
        datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(days=RECEIPT_TTL_DAYS)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    execute_signing(
        conn,
        request,
        envelope,
        signer,
        payload,
        actor=f"external-signer:{signer['id']}",
        evidence_meta={"consent_version": CONSENT_VERSION},
        receipt_credential=(receipt_hash, receipt_expires_at),
    )
    updated = env_db.get_envelope(conn, envelope["id"])
    return {
        "status": "signed",
        "completed": bool(updated and updated["status"] == "done"),
        "receipt_path": (
            f"/index.php/apps/app_api/proxy/filestead_sign/s/receipt/{receipt_token}"
        ),
        "receipt_expires_at": receipt_expires_at,
    }


@router.post("/{token}/decline")
def public_decline(
    token: str,
    payload: DeclineRequest,
    conn: sqlite3.Connection = Depends(get_db),
):
    envelope, signer = _resolve(conn, token)
    _require_email_verified(signer)
    execute_decline(
        conn,
        envelope,
        signer,
        actor=f"external-signer:{signer['id']}",
        reason=payload.reason,
    )
    return {"status": "declined"}


@router.get("/receipt/{token}/data")
def receipt_data(
    token: str,
    conn: sqlite3.Connection = Depends(get_db),
):
    envelope, signer = _resolve_receipt(conn, token)
    return _receipt_summary(conn, envelope, signer)


@router.get("/receipt/{token}/content")
def receipt_content(
    token: str,
    conn: sqlite3.Connection = Depends(get_db),
):
    envelope, _signer = _resolve_receipt(conn, token)
    if envelope["status"] != "done":
        raise HTTPException(status_code=409, detail="final document is not ready")
    documents = doc_db.list_documents(conn, envelope["id"])
    if not documents or not documents[0].get("signed_path"):
        raise HTTPException(status_code=404, detail="final document is unavailable")
    document = documents[0]
    data = _owner_files(envelope).files.download(document["signed_path"])
    verify_document_state(document, data)
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            **NO_STORE,
            "Content-Disposition": (
                f'attachment; filename="filestead-sign-final-{envelope["id"]}.pdf"'
            ),
        },
    )


@router.get("/receipt/{token}/proof")
def receipt_proof(
    token: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    envelope, signer = _resolve_receipt(conn, token)
    proof = _receipt_summary(conn, envelope, signer)
    document = next(iter(doc_db.list_documents(conn, envelope["id"])), None)
    proof["document"] = {
        "sha256_original": document.get("sha256_original") if document else None,
        "sha256_signed": (
            document.get("sha256_signed")
            if proof["completed"] and document
            else None
        ),
    }
    proof["validation"] = None
    if proof["completed"] and document and document.get("signed_path"):
        signed_pdf = _owner_files(envelope).files.download(document["signed_path"])
        actual_hash = hashlib.sha256(signed_pdf).hexdigest()
        if actual_hash != document.get("sha256_signed"):
            raise HTTPException(status_code=409, detail="final document hash mismatch")
        data_dir = request.app.state.db_path.parent
        core_ca.ensure_signing_material(data_dir / "ca")
        report = core_signing.validate_document(signed_pdf, data_dir / "ca" / "ca.pem")
        proof["validation"] = {
            "valid": bool(report) and all(item["bottom_line"] for item in report),
            "signature_count": len(report),
            "signatures": report,
        }
    return JSONResponse(
        proof,
        headers={
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "Content-Disposition": (
                f'attachment; filename="filestead-sign-receipt-{signer["id"]}.json"'
            ),
        },
    )
