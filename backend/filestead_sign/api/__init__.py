"""REST API v1 for the Filestead Sign SPA (served through the AppAPI proxy).

Mutations are only allowed while the envelope is in status 'draft'.
Field coordinates arrive already converted to PDF points, origin
bottom-left, 0-based page index (see filestead_sign/db/fields.py).
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import logging
import math
import os
import re
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from io import BytesIO
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from nc_py_api import NextcloudApp
from nc_py_api.ex_app import nc_app
from pydantic import BaseModel, Field, field_validator, model_validator
from pypdf import PdfReader

from filestead_sign import db
from filestead_sign import delivery
from filestead_sign.core import ca as core_ca
from filestead_sign.core import privacy_review as core_privacy_review
from filestead_sign.core import retention as core_retention
from filestead_sign.core import signature_render as core_signature_render
from filestead_sign.core import signing as core_signing
from filestead_sign.db import documents as doc_db
from filestead_sign.db import envelopes as env_db
from filestead_sign.db import fields as field_db
from filestead_sign.db import privacy as privacy_db
from filestead_sign.db import retention as retention_db
from filestead_sign.db import signatures as sig_db
from filestead_sign.db import signers as signer_db

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")

MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PDF_PAGES = 500
MAX_PDF_PAGE_AREA = 40_000_000
MAX_SIGNATURE_IMAGE_BYTES = 2 * 1024 * 1024
MAX_FIELDS_PER_DOCUMENT = 1_000
_ENVELOPE_MUTATION_LOCKS = tuple(threading.Lock() for _ in range(64))

# A document's bytes change as signers sign (unsigned -> signed -> next
# signer). The AppAPI proxy otherwise stamps proxied responses with
# Cache-Control: max-age=3600, so a client would keep serving the stale
# pre-signing PDF for an hour. Never cache document content.
NO_STORE = {"Cache-Control": "no-store"}


def _safe_upload_name(filename: str | None) -> str:
    """Return one inert Nextcloud path segment for a multipart filename."""
    submitted_name = (filename or "").replace("\\", "/")
    safe_name = PurePosixPath(submitted_name).name
    return "document.pdf" if safe_name in {"", ".", ".."} else safe_name


def _owner_files(envelope: dict[str, Any]) -> NextcloudApp:
    """Files operations always run in the envelope OWNER's file space -
    signers must not need (or get) direct access to the owner's folders."""
    nc = NextcloudApp()
    nc.set_user(envelope["created_by"])
    return nc


TRUST_FORWARDED_FOR = os.environ.get("FILESTEAD_SIGN_TRUST_FORWARDED_FOR", "0") in (
    "1",
    "true",
    "yes",
)


def _client_ip(request: Request) -> str | None:
    """Client address for evidence and rate limiting.

    X-Forwarded-For is client-controlled and only trustworthy behind a proxy
    that overwrites it. We therefore DEFAULT to the direct peer address so a
    client cannot forge the IP recorded in the signature history; set
    FILESTEAD_SIGN_TRUST_FORWARDED_FOR=1 only when a trusted proxy (e.g. the
    Nextcloud front end configured with trusted_proxies) guarantees the
    header. The deployment's proxy topology should be documented (INSTALL.md).
    """
    if TRUST_FORWARDED_FOR:
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return request.client.host if request.client else None


def _capture_client_evidence() -> bool:
    return os.environ.get("FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE", "0").lower() in (
        "1",
        "true",
        "yes",
    )


def _client_evidence(request: Request) -> tuple[str | None, str | None]:
    """Return bounded signature evidence when explicitly enabled."""
    if not _capture_client_evidence():
        return None, None
    user_agent = request.headers.get("user-agent")
    return _client_ip(request), user_agent[:512] if user_agent else None


def _notify(uid: str, subject: str, message: str) -> None:
    """Best effort: a missing notification never breaks the signing flow."""
    try:
        nc = NextcloudApp()
        nc.set_user(uid)
        nc.notifications.create(subject, message)
    except Exception:  # noqa: BLE001
        logger.warning("notification to %s failed", uid, exc_info=True)


def _assert_can_view(conn: sqlite3.Connection, envelope: dict[str, Any], nc: NextcloudApp) -> None:
    uid = _actor(nc)
    if envelope["created_by"] == uid:
        return
    # Drafts are private to their owner. Merely assigning a signer is still
    # preparatory work and must not disclose the document before it is sent.
    if envelope["status"] == "draft":
        raise HTTPException(status_code=403, detail="envelope has not been sent")
    if any(
        s["type"] == "nc_user" and s["nc_uid"] == uid
        for s in signer_db.list_signers(conn, envelope["id"])
    ):
        return
    raise HTTPException(status_code=403, detail="not involved in this envelope")


def _assert_owner(envelope: dict[str, Any], nc: NextcloudApp) -> None:
    if envelope["created_by"] != _actor(nc):
        raise HTTPException(status_code=403, detail="only the owner may do this")


EXTERNAL_LINK_TTL_DAYS = 14
EXTERNAL_RECEIPT_TTL_DAYS = 7
_NO_TOKEN_REPLACEMENT = object()


def issue_external_link(
    conn: sqlite3.Connection,
    signer: dict[str, Any],
    *,
    replace_token_hash: str | None | object = _NO_TOKEN_REPLACEMENT,
) -> dict[str, Any]:
    """Create a fresh signing token for an external signer.

    Only the sha256 hash is stored; the cleartext token exists exactly once
    in this response (and in the link the owner passes on). The path is
    origin-relative - the SPA prefixes window.location.origin.
    """
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    expires_at = (
        datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(days=EXTERNAL_LINK_TTL_DAYS)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    if replace_token_hash is _NO_TOKEN_REPLACEMENT:
        signer_db.set_token(conn, signer["id"], token_hash, expires_at)
    elif not signer_db.replace_token_if_current_and_out(
        conn,
        signer["id"],
        replace_token_hash if isinstance(replace_token_hash, str) else None,
        token_hash,
        expires_at,
    ):
        conn.rollback()
        raise HTTPException(status_code=409, detail="signing link state changed")
    return {
        "signer_id": signer["id"],
        "display_name": signer["display_name"],
        "path": f"/index.php/apps/app_api/proxy/filestead_sign/s/{token}",
        "expires_at": expires_at,
    }


def issue_completion_link(conn: sqlite3.Connection, signer: dict[str, Any]) -> dict[str, Any]:
    """Create a separate emailed completion credential without replacing the browser receipt."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    expires_at = (
        datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(days=EXTERNAL_RECEIPT_TTL_DAYS)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    signer_db.set_completion_token(conn, signer["id"], token_hash, expires_at)
    return {
        "signer_id": signer["id"],
        "display_name": signer["display_name"],
        "path": f"/index.php/apps/app_api/proxy/filestead_sign/s/receipt/{token}",
        "expires_at": expires_at,
    }


def _record_external_mail(
    conn: sqlite3.Connection,
    envelope: dict[str, Any],
    signer: dict[str, Any],
    *,
    kind: Literal["invitation", "reminder", "completion"],
    path: str,
) -> str:
    """Deliver one external message without masking a committed workflow.

    Callers invoke this after committing send/sign/link state. A secondary
    mail-status write must therefore never turn that successful operation
    into a misleading HTTP 500 response.
    """
    status = "failed"
    try:
        email = signer.get("email")
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if not email:
            status = "disabled"
        elif kind == "completion":
            message = delivery.completion_message(
                recipient_name=signer["display_name"],
                title=envelope["title"],
                receipt_path=path,
            )
            status = (
                delivery.send_text_email(email, message[0], message[1])
                if message is not None
                else "disabled"
            )
        else:
            message = delivery.invitation_message(
                recipient_name=signer["display_name"],
                owner=envelope["created_by"],
                title=envelope["title"],
                signing_path=path,
                reminder=kind == "reminder",
            )
            status = (
                delivery.send_text_email(email, message[0], message[1])
                if message is not None
                else "disabled"
            )
        signer_db.record_mail_status(conn, signer["id"], kind=kind, status=status, at=now)
        env_db.add_audit_event(
            conn,
            envelope["id"],
            "system",
            f"signer.mail_{status}",
            {"signer_id": signer["id"], "kind": kind},
        )
        conn.commit()
    except Exception:  # noqa: BLE001 - notification bookkeeping is best effort
        try:
            conn.rollback()
        except sqlite3.Error:
            logger.warning("external mail bookkeeping rollback failed", exc_info=True)
        logger.warning(
            "external %s mail bookkeeping failed for signer %s",
            kind,
            signer.get("id"),
            exc_info=True,
        )
    return status


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    conn = db.connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()


def _actor(nc: NextcloudApp) -> str:
    actor = str(getattr(nc, "user", "") or "").strip()
    if not actor:
        raise HTTPException(status_code=401, detail="authenticated Nextcloud user required")
    return actor


_SIGNER_RESPONSE_FIELDS = (
    "id",
    "envelope_id",
    "order_index",
    "type",
    "display_name",
    "status",
)


def _signer_for_response(
    signer: dict[str, Any], *, viewer_uid: str, owner_uid: str
) -> dict[str, Any]:
    """Return the role-appropriate public signer shape.

    Signing tokens and claim state are internal credentials/concurrency
    metadata and are never API fields. The owner may see signer contact
    details; another signer may see only their own.
    """
    result = {key: signer[key] for key in _SIGNER_RESPONSE_FIELDS}
    is_owner = viewer_uid == owner_uid
    is_self = signer["type"] == "nc_user" and signer.get("nc_uid") == viewer_uid
    if is_owner or is_self:
        result["nc_uid"] = signer.get("nc_uid")
        result["email"] = signer.get("email")
    if is_owner and signer["type"] == "external":
        result["delivery"] = {
            "email_verified_at": signer.get("email_verified_at"),
            "invite_sent_at": signer.get("invite_sent_at"),
            "reminder_sent_at": signer.get("reminder_sent_at"),
            "completion_sent_at": signer.get("completion_sent_at"),
            "last_mail_kind": signer.get("last_mail_kind"),
            "last_mail_status": signer.get("last_mail_status"),
            "last_mail_at": signer.get("last_mail_at"),
        }
    return result


def _envelope_or_404(conn: sqlite3.Connection, envelope_id: int) -> dict[str, Any]:
    envelope = env_db.get_envelope(conn, envelope_id)
    if envelope is None:
        raise HTTPException(status_code=404, detail="envelope not found")
    return envelope


def _require_draft(envelope: dict[str, Any]) -> None:
    if envelope["status"] != "draft":
        raise HTTPException(status_code=409, detail="envelope is not in draft status")


def _document_or_404(conn: sqlite3.Connection, document_id: int) -> dict[str, Any]:
    document = doc_db.get_document(conn, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    return document


# ---------------------------------------------------------------- envelopes


class EnvelopeCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)

    @field_validator("title")
    @classmethod
    def title_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("title must not be blank")
        return value


class RetentionPolicyUpdate(BaseModel):
    draft_days: int = Field(ge=1, le=3650)
    terminal_days: int = Field(ge=1, le=3650)
    ledger_days: int = Field(ge=1, le=3650)
    auto_purge: bool
    delete_files: bool


class RetentionPurgeRequest(BaseModel):
    envelope_ids: list[int] = Field(min_length=1, max_length=500)
    confirmation: Literal["DELETE_ELIGIBLE"]


class RetentionHoldUpdate(BaseModel):
    enabled: bool


def _retention_overview(conn: sqlite3.Connection, owner: str) -> dict[str, Any]:
    policy = retention_db.get_policy(conn, owner)
    candidates = retention_db.list_candidates(conn, owner, policy)
    return {
        "policy": policy,
        "candidates": candidates,
        "candidate_count": len(candidates),
        "candidate_file_count": sum(row["file_count"] for row in candidates),
        "events": retention_db.list_events(conn, owner),
        "nextcloud_notice": (
            "Dateien werden über Nextcloud aus dem aktiven Ordner gelöscht. "
            "Papierkorb, Dateiversionen, Snapshots und Backups unterliegen "
            "weiterhin den Aufbewahrungsregeln des Nextcloud-Betreibers."
        ),
    }


@router.get("/retention")
def retention_overview(
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    return _retention_overview(conn, _actor(nc))


@router.put("/retention/policy")
def update_retention_policy(
    payload: RetentionPolicyUpdate,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    owner = _actor(nc)
    retention_db.set_policy(
        conn,
        owner,
        draft_days=payload.draft_days,
        terminal_days=payload.terminal_days,
        ledger_days=payload.ledger_days,
        auto_purge=payload.auto_purge,
        delete_files=payload.delete_files,
    )
    return _retention_overview(conn, owner)


@router.post("/retention/purge")
def purge_retention_candidates(
    payload: RetentionPurgeRequest,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    owner = _actor(nc)
    owner_nc = NextcloudApp()
    owner_nc.set_user(owner)
    result = core_retention.purge_candidates(
        conn,
        owner=owner,
        files=owner_nc.files,
        trigger="manual",
        envelope_ids=set(payload.envelope_ids),
    )
    return {**result, "overview": _retention_overview(conn, owner)}


@router.get("/envelopes")
def list_envelopes(
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    return env_db.list_envelopes(conn, for_user=_actor(nc))


@router.post("/envelopes", status_code=201)
def create_envelope(
    payload: EnvelopeCreate,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    return env_db.create_envelope(conn, payload.title, _actor(nc))


@router.put("/envelopes/{envelope_id}/retention-hold")
def update_retention_hold(
    envelope_id: int,
    payload: RetentionHoldUpdate,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    envelope = _envelope_or_404(conn, envelope_id)
    _assert_owner(envelope, nc)
    retention_db.set_hold(
        conn,
        envelope_id,
        _actor(nc),
        enabled=payload.enabled,
    )
    env_db.add_audit_event(
        conn,
        envelope_id,
        _actor(nc),
        "retention.hold_enabled" if payload.enabled else "retention.hold_disabled",
    )
    conn.commit()
    return {"envelope_id": envelope_id, "retention_hold": payload.enabled}


@router.get("/envelopes/{envelope_id}")
def envelope_detail(
    envelope_id: int,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    envelope = _envelope_or_404(conn, envelope_id)
    _assert_can_view(conn, envelope, nc)
    documents = doc_db.list_documents(conn, envelope_id)
    for document in documents:
        document["fields"] = field_db.list_fields(conn, document["id"])
    envelope["documents"] = documents
    viewer_uid = _actor(nc)
    envelope["can_manage"] = viewer_uid == envelope["created_by"]
    envelope["signers"] = [
        _signer_for_response(signer, viewer_uid=viewer_uid, owner_uid=envelope["created_by"])
        for signer in signer_db.list_signers(conn, envelope_id)
    ]
    return envelope


@router.get("/envelopes/{envelope_id}/export")
def export_envelope(
    envelope_id: int,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    """Owner-only machine-readable manifest for access and portability work."""
    envelope = _envelope_or_404(conn, envelope_id)
    _assert_owner(envelope, nc)
    manifest = privacy_db.build_envelope_export(conn, envelope_id)
    assert manifest is not None
    return JSONResponse(
        manifest,
        headers={
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "Content-Disposition": (
                f'attachment; filename="filestead-sign-envelope-{envelope_id}-export.json"'
            ),
        },
    )


@router.get("/envelopes/{envelope_id}/completion")
def envelope_completion(
    envelope_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    """Return a privacy-minimised proof summary for a completed envelope."""
    envelope = _envelope_or_404(conn, envelope_id)
    _assert_can_view(conn, envelope, nc)
    if envelope["status"] != "done":
        raise HTTPException(status_code=409, detail="envelope is not completed")

    documents = doc_db.list_documents(conn, envelope_id)
    if len(documents) != 1 or not documents[0].get("signed_path"):
        raise HTTPException(status_code=409, detail="completed document is unavailable")
    document = documents[0]
    signed_pdf = _owner_files(envelope).files.download(document["signed_path"])
    signed_hash = verify_document_state(document, signed_pdf)

    data_dir = request.app.state.db_path.parent
    core_ca.ensure_signing_material(data_dir / "ca")
    try:
        validation = core_signing.validate_document(signed_pdf, data_dir / "ca" / "ca.pem")
    except Exception:  # noqa: BLE001 - a damaged final file is evidence, not a crash
        logger.warning("completion validation failed for envelope %s", envelope_id, exc_info=True)
        validation = []

    signature_rows = conn.execute(
        """SELECT s.id AS signer_id, s.display_name, s.status,
                  sg.signed_at, sg.appearance, sg.cert_fingerprint
           FROM signer s
           LEFT JOIN signature sg ON sg.signer_id = s.id
           WHERE s.envelope_id = ?
           ORDER BY s.order_index, s.id""",
        (envelope_id,),
    ).fetchall()
    signers = [
        {
            "id": row["signer_id"],
            "display_name": row["display_name"],
            "status": row["status"],
            "signed_at": row["signed_at"],
            "appearance": row["appearance"],
            "cert_fingerprint": row["cert_fingerprint"],
        }
        for row in signature_rows
    ]

    audit_rows = conn.execute(
        """SELECT action, at
           FROM audit_event
           WHERE envelope_id = ?
             AND action IN (
                 'envelope.created', 'envelope.sent',
                 'signer.signed', 'envelope.completed'
             )
           ORDER BY at, id""",
        (envelope_id,),
    ).fetchall()
    timeline = [{"action": row["action"], "at": row["at"]} for row in audit_rows]
    completed_at = next(
        (event["at"] for event in reversed(timeline) if event["action"] == "envelope.completed"),
        envelope["updated_at"],
    )
    all_valid = bool(validation) and all(item["bottom_line"] for item in validation)

    return JSONResponse(
        {
            "envelope_id": envelope_id,
            "completed_at": completed_at,
            "signature_level": "SES",
            "document": {
                "id": document["id"],
                "sha256_original": document["sha256_original"],
                "sha256_signed": signed_hash,
            },
            "signers": signers,
            "validation": {
                "valid": all_valid,
                "signature_count": len(validation),
                "signatures": validation,
            },
            "timeline": timeline,
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


# ---------------------------------------------------------------- documents


@router.post("/envelopes/{envelope_id}/documents", status_code=201)
def upload_document(
    envelope_id: int,
    file: UploadFile,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    envelope = _envelope_or_404(conn, envelope_id)
    _assert_owner(envelope, nc)
    _require_draft(envelope)

    data = file.file.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="PDF larger than 50 MB")
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=415, detail="not a PDF file")
    try:
        reader = PdfReader(BytesIO(data))
        if len(reader.pages) > MAX_PDF_PAGES:
            raise HTTPException(
                status_code=422,
                detail=f"PDF has more than {MAX_PDF_PAGES} pages",
            )
        pages = list(reader.pages)
        if any(int(page.rotation or 0) % 360 != 0 for page in pages):
            raise HTTPException(
                status_code=422,
                detail="rotated PDF pages are not supported yet; normalize page rotation first",
            )
        page_sizes = []
        for page in pages:
            user_unit = float(page.get("/UserUnit", 1) or 1)
            media = tuple(float(value) for value in page.mediabox)
            crop = tuple(float(value) for value in page.cropbox)
            if user_unit != 1 or media[:2] != (0.0, 0.0) or crop != media:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "non-default PDF page geometry is not supported yet; "
                        "normalize MediaBox, CropBox and UserUnit first"
                    ),
                )
            width, height = float(page.mediabox.width), float(page.mediabox.height)
            if (
                not math.isfinite(width)
                or not math.isfinite(height)
                or width <= 0
                or height <= 0
                or width * height > MAX_PDF_PAGE_AREA
            ):
                raise HTTPException(status_code=422, detail="PDF page dimensions are unsupported")
            page_sizes.append([width, height])
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - any parse failure means bad input
        raise HTTPException(status_code=415, detail=f"unreadable PDF: {exc}") from exc
    if not page_sizes:
        raise HTTPException(status_code=415, detail="PDF has no pages")

    sha256 = hashlib.sha256(data).hexdigest()
    safe_name = _safe_upload_name(file.filename)
    remote_dir = f"FilesteadSign/envelope-{envelope_id}"
    remote_path = f"{remote_dir}/{safe_name}"
    upload_lock = _ENVELOPE_MUTATION_LOCKS[
        envelope_id % len(_ENVELOPE_MUTATION_LOCKS)
    ]
    with upload_lock:
        # Recheck after parsing and serialize uploads for this envelope. A
        # second in-process request must not pass the one-document guard while
        # the first one is between its storage and database writes.
        envelope = _envelope_or_404(conn, envelope_id)
        _assert_owner(envelope, nc)
        _require_draft(envelope)
        if doc_db.list_documents(conn, envelope_id):
            raise HTTPException(
                status_code=409,
                detail="envelope already has a document (one document per envelope in v1)",
            )
        try:
            nc.files.makedirs(remote_dir, exist_ok=True)
            nc.files.upload(remote_path, data)
            return doc_db.create_document(
                conn,
                envelope_id,
                remote_path,
                sha256,
                len(page_sizes),
                page_sizes,
                _actor(nc),
            )
        except Exception:
            conn.rollback()
            _delete_nextcloud_file_best_effort(nc.files, remote_path, "uncommitted upload")
            raise


@router.get("/documents/{document_id}/content")
def document_content(
    document_id: int,
    original: bool = False,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    """Current state of the document: the signed version once it exists,
    unless ?original=true. Downloaded in the owner's file space."""
    document = _document_or_404(conn, document_id)
    envelope = _envelope_or_404(conn, document["envelope_id"])
    _assert_can_view(conn, envelope, nc)
    path = document["original_path"]
    if not original and document.get("signed_path"):
        path = document["signed_path"]
    data = _owner_files(envelope).files.download(path)
    verify_document_state(document, data, original=original)
    return Response(content=data, media_type="application/pdf", headers=NO_STORE)


@router.post("/documents/{document_id}/privacy-review")
def review_document_privacy(
    document_id: int,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    """Run an owner-triggered, non-persistent review of embedded PDF text."""

    document = _document_or_404(conn, document_id)
    envelope = _envelope_or_404(conn, document["envelope_id"])
    _assert_owner(envelope, nc)
    _require_draft(envelope)
    pdf_bytes = _owner_files(envelope).files.download(document["original_path"])
    verify_document_state(document, pdf_bytes)
    try:
        result = core_privacy_review.review_pdf(pdf_bytes)
    except core_privacy_review.PrivacyReviewInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except core_privacy_review.PrivacyReviewError as exc:
        raise HTTPException(
            status_code=503,
            detail="Datenschutz-Check ist vorübergehend nicht verfügbar",
        ) from exc
    return JSONResponse(result, headers=NO_STORE)


# ------------------------------------------------------------------- fields


class FieldIn(BaseModel):
    page: int = Field(ge=0)
    x: float
    y: float
    w: float = Field(gt=0)
    h: float = Field(gt=0)
    kind: Literal["signature", "initials", "date", "text", "checkbox"] = "signature"
    signer_id: int | None = None
    required: bool = True


FieldPayload = Annotated[list[FieldIn], Field(max_length=MAX_FIELDS_PER_DOCUMENT)]


@router.put("/documents/{document_id}/fields")
def put_fields(
    document_id: int,
    payload: FieldPayload,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    document = _document_or_404(conn, document_id)
    envelope_id = document["envelope_id"]
    mutation_lock = _ENVELOPE_MUTATION_LOCKS[
        envelope_id % len(_ENVELOPE_MUTATION_LOCKS)
    ]
    with mutation_lock:
        document = _document_or_404(conn, document_id)
        envelope = _envelope_or_404(conn, envelope_id)
        _assert_owner(envelope, nc)
        _require_draft(envelope)

        known_signers = {s["id"] for s in signer_db.list_signers(conn, envelope_id)}
        page_count = document.get("page_count") or 0
        page_sizes = document.get("page_sizes") or []
        for field in payload:
            if page_count and field.page >= page_count:
                raise HTTPException(status_code=422, detail=f"page {field.page} out of range")
            if field.signer_id is not None and field.signer_id not in known_signers:
                raise HTTPException(status_code=422, detail=f"unknown signer_id {field.signer_id}")
            coordinates = (field.x, field.y, field.w, field.h)
            if not all(math.isfinite(value) for value in coordinates):
                raise HTTPException(status_code=422, detail="field coordinates must be finite")
            if field.x < 0 or field.y < 0:
                raise HTTPException(status_code=422, detail="field coordinates must be on the page")
            if field.page < len(page_sizes):
                page_width, page_height = page_sizes[field.page]
                if field.x + field.w > page_width or field.y + field.h > page_height:
                    raise HTTPException(
                        status_code=422,
                        detail="field rectangle exceeds page bounds",
                    )

        return field_db.replace_fields(
            conn,
            document_id,
            envelope_id,
            [f.model_dump() for f in payload],
            _actor(nc),
        )


# ------------------------------------------------------------------ signers


class SignerIn(BaseModel):
    type: Literal["nc_user", "external"]
    display_name: str = Field(min_length=1, max_length=200)
    nc_uid: str | None = Field(default=None, min_length=1, max_length=255)
    email: str | None = Field(default=None, max_length=320)
    order_index: int = Field(default=0, ge=0, le=1_000_000)

    @field_validator("display_name")
    @classmethod
    def display_name_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("display_name must not be blank")
        return value


@router.post("/envelopes/{envelope_id}/signers", status_code=201)
def add_signer(
    envelope_id: int,
    payload: SignerIn,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    nc_uid = payload.nc_uid.strip() if payload.nc_uid else None
    email = payload.email.strip() if payload.email else None
    if payload.type == "nc_user" and not nc_uid:
        raise HTTPException(status_code=422, detail="nc_uid required for nc_user")
    if payload.type == "external" and not email:
        raise HTTPException(status_code=422, detail="email required for external signer")
    if email and not delivery.valid_mailbox(email):
        raise HTTPException(status_code=422, detail="invalid email address")
    mutation_lock = _ENVELOPE_MUTATION_LOCKS[
        envelope_id % len(_ENVELOPE_MUTATION_LOCKS)
    ]
    with mutation_lock:
        envelope = _envelope_or_404(conn, envelope_id)
        _assert_owner(envelope, nc)
        _require_draft(envelope)
        signer = signer_db.add_signer(
            conn,
            envelope_id,
            payload.type,
            payload.display_name,
            _actor(nc),
            order_index=payload.order_index,
            nc_uid=nc_uid if payload.type == "nc_user" else None,
            email=email if payload.type == "external" else None,
        )
    return _signer_for_response(signer, viewer_uid=_actor(nc), owner_uid=envelope["created_by"])


@router.delete("/signers/{signer_id}", status_code=204)
def delete_signer(
    signer_id: int,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    signer = signer_db.get_signer(conn, signer_id)
    if signer is None:
        raise HTTPException(status_code=404, detail="signer not found")
    envelope_id = signer["envelope_id"]
    mutation_lock = _ENVELOPE_MUTATION_LOCKS[
        envelope_id % len(_ENVELOPE_MUTATION_LOCKS)
    ]
    with mutation_lock:
        signer = signer_db.get_signer(conn, signer_id)
        if signer is None:
            raise HTTPException(status_code=404, detail="signer not found")
        envelope = _envelope_or_404(conn, envelope_id)
        _assert_owner(envelope, nc)
        _require_draft(envelope)
        signer_db.delete_signer(conn, signer_id, _actor(nc))
    return Response(status_code=204)


# --------------------------------------------------------------- validation


@router.post("/validate")
def validate_pdf(
    file: UploadFile,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    """Validate any uploaded PDF against the Filestead Sign app CA."""
    data = file.file.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="PDF larger than 50 MB")
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=415, detail="not a PDF file")
    data_dir = request.app.state.db_path.parent
    core_ca.ensure_signing_material(data_dir / "ca")
    try:
        report = core_signing.validate_document(data, data_dir / "ca" / "ca.pem")
    except Exception as exc:  # noqa: BLE001 - unreadable/damaged input
        raise HTTPException(status_code=415, detail=f"unreadable PDF: {exc}") from exc
    return {"signatures": report, "valid": bool(report) and all(r["bottom_line"] for r in report)}


# ------------------------------------------------------------- signing flow


@router.post("/envelopes/{envelope_id}/send")
def send_envelope(
    envelope_id: int,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    mutation_lock = _ENVELOPE_MUTATION_LOCKS[
        envelope_id % len(_ENVELOPE_MUTATION_LOCKS)
    ]
    with mutation_lock:
        envelope = _envelope_or_404(conn, envelope_id)
        _assert_owner(envelope, nc)
        _require_draft(envelope)

        documents = doc_db.list_documents(conn, envelope_id)
        signers = signer_db.list_signers(conn, envelope_id)
        if not documents:
            raise HTTPException(status_code=422, detail="envelope has no document")
        if not signers:
            raise HTTPException(status_code=422, detail="envelope has no signers")
        if any(s["type"] == "external" and not s.get("email") for s in signers):
            raise HTTPException(
                status_code=422,
                detail="every external signer needs an email address",
            )
        # Validate against the document that will actually be signed (the
        # first one) - checking all of them would pass envelopes whose fields
        # sit on a document the signing pass never looks at.
        document = documents[0]
        all_fields = field_db.list_fields(conn, document["id"])
        # Deleting a signer deliberately leaves their draft fields in place
        # with signer_id = NULL so the owner can see and repair the layout.
        # Such fields can never be stamped, so sending the envelope would
        # silently turn a visible planned field into a permanently blank one.
        if any(field["signer_id"] is None for field in all_fields):
            raise HTTPException(
                status_code=422,
                detail="every field must be assigned to a signer",
            )
        for signer in signers:
            has_signature_field = any(
                f["signer_id"] == signer["id"] and f["kind"] == "signature"
                for f in all_fields
            )
            if not has_signature_field:
                raise HTTPException(
                    status_code=422,
                    detail=f"signer '{signer['display_name']}' has no signature field",
                )

        # Do not send invitations for a file that has already changed in the
        # owner's Nextcloud storage. The later signing guard remains the
        # authoritative TOCTOU check.
        current_pdf = _owner_files(envelope).files.download(document["original_path"])
        verify_document_state(document, current_pdf)

        # This compare-and-swap is the database serialization point. The
        # process lock keeps draft editors and uploads out of the transition;
        # the CAS also rejects a stale second send request after the first one
        # commits.
        if not env_db.set_status_if(conn, envelope_id, "out", "draft"):
            conn.rollback()
            raise HTTPException(status_code=409, detail="envelope state changed")
        external_links = [
            issue_external_link(conn, signer)
            for signer in signers
            if signer["type"] == "external"
        ]
        first = signer_db.next_pending_signer(conn, envelope_id)
        assert first is not None
        signer_db.set_status(conn, first["id"], "notified")
        env_db.add_audit_event(conn, envelope_id, _actor(nc), "envelope.sent", None)
        conn.commit()
    if first["type"] == "nc_user" and first["nc_uid"]:
        _notify(
            first["nc_uid"],
            "Unterschrift angefragt",
            f"'{envelope['title']}' wartet auf deine Unterschrift in Filestead Sign.",
        )
    elif first["type"] == "external":
        first_link = next(link for link in external_links if link["signer_id"] == first["id"])
        _record_external_mail(
            conn,
            envelope,
            first,
            kind="invitation",
            path=first_link["path"],
        )
    detail = envelope_detail(envelope_id, conn, nc)
    detail["external_links"] = external_links
    return detail


@router.get("/inbox")
def my_inbox(
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    """Envelopes where it is the calling user's turn to sign."""
    uid = _actor(nc)
    rows = conn.execute(
        """SELECT s.id AS signer_id, s.envelope_id, e.title, e.created_by
           FROM signer s JOIN envelope e ON e.id = s.envelope_id
           WHERE e.status = 'out' AND s.type = 'nc_user' AND s.nc_uid = ?
             AND s.status != 'signed'
             AND NOT EXISTS (
                 SELECT 1 FROM signer p
                 WHERE p.envelope_id = s.envelope_id AND p.status != 'signed'
                   AND (p.order_index < s.order_index
                        OR (p.order_index = s.order_index AND p.id < s.id))
             )
           ORDER BY s.envelope_id""",
        (uid,),
    ).fetchall()
    items = []
    for row in rows:
        documents = doc_db.list_documents(conn, row["envelope_id"])
        if not documents:
            continue
        document = documents[0]
        my_fields = [
            f
            for f in field_db.list_fields(conn, document["id"])
            if f["signer_id"] == row["signer_id"]
        ]
        items.append(
            {
                "signer_id": row["signer_id"],
                "envelope_id": row["envelope_id"],
                "title": row["title"],
                "owner": row["created_by"],
                "document_id": document["id"],
                "field_count": len(my_fields),
            }
        )
    return items


# base64 of a 2 MB image is ~2.7 MB of text; cap the STRING length so an
# oversized body is rejected by validation before it is decoded.
MAX_IMAGE_DATA_CHARS = (MAX_SIGNATURE_IMAGE_BYTES * 4) // 3 + 64
MAX_SIGNATURE_PIXELS = 4_000_000  # e.g. 2000x2000; guards against decompression bombs
MAX_SIGNATURE_DIM = 5000
TIMEZONE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9+_-]*(?:/[A-Za-z0-9+_-]+){0,2}")


class SignRequest(BaseModel):
    appearance: Literal["drawn", "typed", "image"]
    # base64 PNG, optionally as a data URL
    image_data: str | None = Field(default=None, max_length=MAX_IMAGE_DATA_CHARS)
    typed_name: str | None = Field(default=None, max_length=200)
    # Handwriting face for a typed signature. Validated against the product's
    # style list, not against the font files on disk: a missing file is a
    # deployment fault the renderer logs and works around, not a bad request.
    typed_style: str | None = Field(default=None, max_length=32)
    # IANA zone the signer's browser reports, so a date field prints the day
    # the signer is actually living. Only the shape is checked here: a zone
    # this server does not know must fall back (core.signing does that), not
    # refuse a signature. It is used to render and then dropped - it is a
    # weak location signal and belongs in no record, like the client IP that
    # is opt-in for the same reason.
    timezone: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _typed_name_required(self) -> SignRequest:
        if self.appearance != "typed":
            return self
        typed_name = (self.typed_name or "").strip()
        if not typed_name:
            raise ValueError("typed_name required for typed signature")
        if "\n" in typed_name or "\r" in typed_name:
            raise ValueError("typed_name must be a single line")
        self.typed_name = typed_name
        return self

    @field_validator("typed_style")
    @classmethod
    def _known_style(cls, value: str | None) -> str | None:
        if value is not None and value not in core_signature_render.STYLE_LABELS:
            raise ValueError(
                "unknown signature style; expected one of "
                + ", ".join(core_signature_render.STYLE_LABELS)
            )
        return value

    @field_validator("timezone")
    @classmethod
    def _plausible_timezone(cls, value: str | None) -> str | None:
        # "Europe/Berlin", "UTC", "America/Argentina/Buenos_Aires". zoneinfo
        # rejects traversal itself, but a name that cannot be a zone has no
        # business reaching it.
        if value is not None and not TIMEZONE_NAME.fullmatch(value):
            raise ValueError("timezone must be an IANA zone name")
        return value


def _decode_signature_image(payload: SignRequest) -> bytes | None:
    """Decode, bound and re-encode the signature image.

    Bounds the base64 length, the byte size, the pixel count and the
    dimensions, then re-encodes to a clean PNG so only pixels we validated
    (no ancillary chunks) reach the signing core.
    """
    if payload.appearance == "typed":
        return None
    if not payload.image_data:
        raise HTTPException(status_code=422, detail="image_data required")
    raw = payload.image_data
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    try:
        data = base64.b64decode(raw, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail="image_data is not base64") from exc
    if len(data) > MAX_SIGNATURE_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="signature image too large")
    if not data.startswith(b"\x89PNG"):
        raise HTTPException(status_code=415, detail="signature image must be PNG")

    try:
        from PIL import Image

        with Image.open(BytesIO(data)) as img:
            if (
                img.width > MAX_SIGNATURE_DIM
                or img.height > MAX_SIGNATURE_DIM
                or img.width * img.height > MAX_SIGNATURE_PIXELS
            ):
                raise HTTPException(status_code=413, detail="signature image too large")
            rgba = img.convert("RGBA")
            # A signature image must carry a mark that remains visible on the
            # white PDF page.  Merely having pixels or an alpha channel is not
            # enough: an opaque white scan and a fully transparent canvas both
            # used to pass validation and could complete a signing task without
            # a visible signature.
            on_white = Image.alpha_composite(
                Image.new("RGBA", rgba.size, "white"), rgba
            ).convert("L")
            if on_white.getextrema()[0] >= 246:
                raise HTTPException(
                    status_code=422, detail="signature image has no visible ink"
                )
            clean = BytesIO()
            rgba.save(clean, format="PNG")
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - any decode failure = bad input
        raise HTTPException(status_code=415, detail=f"unreadable signature image: {exc}") from exc
    return clean.getvalue()


@router.post("/signers/{signer_id}/sign")
def sign(
    signer_id: int,
    payload: SignRequest,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    signer = signer_db.get_signer(conn, signer_id)
    if signer is None:
        raise HTTPException(status_code=404, detail="signer not found")
    envelope = _envelope_or_404(conn, signer["envelope_id"])
    if envelope["status"] != "out":
        raise HTTPException(status_code=409, detail="envelope is not out for signing")
    uid = _actor(nc)
    if signer["type"] != "nc_user" or signer["nc_uid"] != uid:
        raise HTTPException(status_code=403, detail="not your signature task")
    if signer["status"] == "signed":
        raise HTTPException(status_code=409, detail="already signed")
    if not signer_db.is_signers_turn(conn, signer):
        raise HTTPException(status_code=409, detail="not your turn yet")

    execute_signing(conn, request, envelope, signer, payload, actor=uid)
    return envelope_detail(envelope["id"], conn, nc)


def verify_document_state(
    document: dict[str, Any], pdf_bytes: bytes, *, original: bool = False
) -> str:
    """Guard against the file changing behind Filestead Sign's back.

    The PDFs live in the owner's Nextcloud files, where they can be
    replaced or edited outside this app. Signing whatever happens to be
    there would let a swapped file inherit the recorded signatures of the
    previous ones, so the bytes must match the hash we recorded when we
    last wrote them. Returns the verified hash.
    """
    actual = hashlib.sha256(pdf_bytes).hexdigest()
    expected = document.get("sha256_original")
    if not original and document.get("signed_path"):
        expected = document.get("sha256_signed")
    if not expected:
        raise HTTPException(
            status_code=409,
            detail="document integrity metadata is unavailable",
        )
    if actual != expected:
        raise HTTPException(
            status_code=409,
            detail="document changed outside Filestead Sign since it was last recorded",
        )
    return actual


def _delete_nextcloud_file_best_effort(files, path: str | None, label: str) -> None:
    """Remove an uncommitted file without masking the primary failure."""
    if files is None or path is None:
        return
    try:
        files.delete(path)
    except (FileNotFoundError, KeyError):
        return
    except Exception as exc:  # noqa: BLE001 - cleanup must not replace the primary failure
        if getattr(exc, "status_code", None) == 404:
            return
        logger.warning("failed to delete %s %s", label, path, exc_info=True)


def execute_signing(
    conn: sqlite3.Connection,
    request: Request,
    envelope: dict[str, Any],
    signer: dict[str, Any],
    payload: SignRequest,
    actor: str,
    *,
    evidence_meta: dict[str, Any] | None = None,
    receipt_credential: tuple[str, str] | None = None,
) -> None:
    """Shared signing executor for the internal and the public endpoint.

    Callers are responsible for the authorization checks (whose task it is);
    turn/status checks happen here so both paths stay consistent.
    """
    if envelope["status"] != "out":
        raise HTTPException(status_code=409, detail="envelope is not out for signing")
    if signer["status"] == "signed":
        raise HTTPException(status_code=409, detail="already signed")
    if not signer_db.is_signers_turn(conn, signer):
        raise HTTPException(status_code=409, detail="not your turn yet")

    documents = doc_db.list_documents(conn, envelope["id"])
    if not documents:
        raise HTTPException(status_code=422, detail="envelope has no document")
    document = documents[0]
    my_fields = [
        core_signing.FieldBox(
            page=f["page"], x=f["x"], y=f["y"], w=f["w"], h=f["h"], kind=f["kind"]
        )
        for f in field_db.list_fields(conn, document["id"])
        if f["signer_id"] == signer["id"]
    ]
    image_png = _decode_signature_image(payload)

    # Everything above is cheap validation; from here on the pass does slow
    # I/O, so claim the task first - the claim is the serialization point
    # against a parallel request for the same signer, and its token stops a
    # stale-taken-over older request from finalizing.
    claim_token = signer_db.claim_for_signing(conn, signer["id"])
    if claim_token is None:
        raise HTTPException(status_code=409, detail="signing already in progress")

    # --- slow I/O (download, sign, upload) outside any DB transaction ---
    next_external_link: dict[str, Any] | None = None
    completion_links: list[tuple[dict[str, Any], dict[str, Any]]] = []
    owner_nc = None
    uploaded_path: str | None = None
    try:
        owner_nc = _owner_files(envelope)
        base_path = document.get("signed_path") or document["original_path"]
        pdf_bytes = owner_nc.files.download(base_path)
        verify_document_state(document, pdf_bytes)

        data_dir = request.app.state.db_path.parent
        p12_path, passphrase = core_ca.ensure_signing_material(data_dir / "ca")
        result = core_signing.sign_for_signer(
            pdf_bytes,
            my_fields,
            signer_name=signer["display_name"],
            field_name=f"FilesteadSign_e{envelope['id']}_s{signer['id']}",
            p12_path=p12_path,
            passphrase=passphrase,
            image_png=image_png,
            typed_text=payload.typed_name,
            typed_style=payload.typed_style,
            timezone_name=payload.timezone,
            reason=f"Signed via Filestead Sign by {signer['display_name']}",
        )

        # Immutable per-round path: never overwrite the last CONFIRMED
        # version. round = confirmed signatures so far + 1; if the pass
        # crashes after upload but before the DB commit, the DB still points
        # at the previous confirmed file (hash matches). The claim suffix
        # also prevents a stale worker from deleting a newer worker's file.
        round_no = (
            conn.execute(
                "SELECT COUNT(*) FROM signature s JOIN signer sg ON sg.id = s.signer_id "
                "WHERE sg.envelope_id = ?",
                (envelope["id"],),
            ).fetchone()[0]
            + 1
        )
        stem = PurePosixPath(document["original_path"]).stem
        signed_path = (
            f"FilesteadSign/envelope-{envelope['id']}/"
            f"{stem}.signed.{round_no}.{claim_token[:12]}.pdf"
        )
        uploaded_path = signed_path
        owner_nc.files.upload(signed_path, result.pdf)
        signed_hash = hashlib.sha256(result.pdf).hexdigest()
    except HTTPException:
        _delete_nextcloud_file_best_effort(
            owner_nc.files if owner_nc else None, uploaded_path, "uncommitted signed round"
        )
        signer_db.release_claim(conn, signer["id"], claim_token)
        raise
    except Exception:
        _delete_nextcloud_file_best_effort(
            owner_nc.files if owner_nc else None, uploaded_path, "uncommitted signed round"
        )
        signer_db.release_claim(conn, signer["id"], claim_token)
        raise

    # --- atomic finalize: one transaction, coordinated with void/decline ---
    try:
        # CAS the signer to 'signed' only if we still hold the claim, the
        # envelope is still out and this is still our turn. A no-op means a
        # concurrent void/decline (or takeover) changed the state - abort
        # rather than overwrite it.
        if not signer_db.mark_signed_if_current(conn, signer, claim_token):
            conn.rollback()
            raise HTTPException(status_code=409, detail="envelope state changed during signing")
        # The old public credential must stop working in the same commit that
        # records the signature. This also prevents an earlier external signer
        # from reading later incremental document revisions.
        signer_db.revoke_token(conn, signer["id"])
        if receipt_credential is not None:
            signer_db.set_receipt_token(
                conn, signer["id"], receipt_credential[0], receipt_credential[1]
            )
        client_ip, user_agent = _client_evidence(request)
        sig_db.create_signature(
            conn,
            signer["id"],
            client_ip,
            user_agent,
            payload.appearance,
            result.cert_fingerprint,
            typed_style=(
                payload.typed_style or core_signature_render.DEFAULT_STYLE
                if payload.appearance == "typed"
                else None
            ),
        )
        doc_db.set_signed(conn, document["id"], signed_path, signed_hash)
        audit_meta = {
            "signer_id": signer["id"],
            "field": result.signature_field_name,
            "appearance": payload.appearance,
        }
        if payload.appearance == "typed":
            audit_meta["typed_style"] = (
                payload.typed_style or core_signature_render.DEFAULT_STYLE
            )
        if evidence_meta:
            audit_meta.update(evidence_meta)
        env_db.add_audit_event(
            conn,
            envelope["id"],
            actor,
            "signer.signed",
            audit_meta,
        )
        next_signer = signer_db.next_pending_signer(conn, envelope["id"])
        completed = False
        if next_signer is None:
            # CAS out->done; if a void raced in first, void wins and this
            # no-ops (the signature still landed, the envelope stays void).
            completed = env_db.set_status_if(conn, envelope["id"], "done", "out")
            if completed:
                env_db.add_audit_event(conn, envelope["id"], "system", "envelope.completed", None)
                for completed_signer in signer_db.list_signers(conn, envelope["id"]):
                    if (
                        completed_signer["type"] == "external"
                        and completed_signer["status"] == "signed"
                        and completed_signer.get("email")
                    ):
                        completion_links.append(
                            (completed_signer, issue_completion_link(conn, completed_signer))
                        )
        else:
            signer_db.set_status(conn, next_signer["id"], "notified")
            if next_signer["type"] == "external":
                next_external_link = issue_external_link(conn, next_signer)
        conn.commit()
    except HTTPException:
        conn.rollback()
        signer_db.release_claim(conn, signer["id"], claim_token)
        _delete_nextcloud_file_best_effort(
            owner_nc.files if owner_nc else None, uploaded_path, "uncommitted signed round"
        )
        raise
    except Exception:
        conn.rollback()
        signer_db.release_claim(conn, signer["id"], claim_token)
        _delete_nextcloud_file_best_effort(
            owner_nc.files if owner_nc else None, uploaded_path, "uncommitted signed round"
        )
        raise

    # notifications only after a successful commit
    if next_signer is None:
        if completed:
            _notify(
                envelope["created_by"],
                "Vorgang abgeschlossen",
                f"'{envelope['title']}' wurde von allen unterschrieben.",
            )
    elif next_signer["type"] == "nc_user" and next_signer["nc_uid"]:
        _notify(
            next_signer["nc_uid"],
            "Unterschrift angefragt",
            f"'{envelope['title']}' wartet auf deine Unterschrift in Filestead Sign.",
        )
    elif next_external_link is not None:
        _record_external_mail(
            conn,
            envelope,
            next_signer,
            kind="invitation",
            path=next_external_link["path"],
        )
    for completed_signer, completion_link in completion_links:
        _record_external_mail(
            conn,
            envelope,
            completed_signer,
            kind="completion",
            path=completion_link["path"],
        )


def execute_decline(
    conn: sqlite3.Connection,
    envelope: dict[str, Any],
    signer: dict[str, Any],
    actor: str,
    reason: str | None,
) -> None:
    """Shared decline executor: one refusal stops the whole envelope."""
    if envelope["status"] != "out":
        raise HTTPException(status_code=409, detail="envelope is not out for signing")
    if signer["status"] == "signed":
        raise HTTPException(status_code=409, detail="already signed")
    # Declining ends the envelope for everyone, so it needs the same turn
    # guard as signing: external links exist from send time on, and a later
    # signer must not be able to stop a run that has not reached them.
    if not signer_db.is_signers_turn(conn, signer):
        raise HTTPException(status_code=409, detail="not your turn yet")
    # CAS the envelope out->declined first; if a concurrent sign/void already
    # moved it off 'out', this no-ops rather than clobbering that outcome.
    if not env_db.set_status_if(conn, envelope["id"], "declined", "out"):
        conn.rollback()
        raise HTTPException(status_code=409, detail="envelope state changed")
    signer_db.set_status(conn, signer["id"], "declined")
    signer_db.revoke_external_tokens(conn, envelope["id"])
    env_db.add_audit_event(
        conn,
        envelope["id"],
        actor,
        "signer.declined",
        {"signer_id": signer["id"], "reason": (reason or "")[:500]},
    )
    conn.commit()
    _notify(
        envelope["created_by"],
        "Unterschrift abgelehnt",
        f"'{envelope['title']}': {signer['display_name']} hat abgelehnt.",
    )


class DeclineRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


@router.post("/signers/{signer_id}/decline")
def decline(
    signer_id: int,
    payload: DeclineRequest,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    signer = signer_db.get_signer(conn, signer_id)
    if signer is None:
        raise HTTPException(status_code=404, detail="signer not found")
    envelope = _envelope_or_404(conn, signer["envelope_id"])
    uid = _actor(nc)
    if signer["type"] != "nc_user" or signer["nc_uid"] != uid:
        raise HTTPException(status_code=403, detail="not your signature task")
    execute_decline(conn, envelope, signer, uid, payload.reason)
    return envelope_detail(envelope["id"], conn, nc)


@router.post("/envelopes/{envelope_id}/void")
def void_envelope(
    envelope_id: int,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    envelope = _envelope_or_404(conn, envelope_id)
    _assert_owner(envelope, nc)
    # CAS out->void: loses cleanly to a signature that finalized first (the
    # envelope is already done), rather than a lost-update race.
    if not env_db.set_status_if(conn, envelope_id, "void", "out"):
        raise HTTPException(status_code=409, detail="only sent envelopes can be voided")
    signer_db.revoke_external_tokens(conn, envelope_id)
    env_db.add_audit_event(conn, envelope_id, _actor(nc), "envelope.voided", None)
    conn.commit()
    return envelope_detail(envelope_id, conn, nc)


@router.post("/signers/{signer_id}/link")
def regenerate_link(
    signer_id: int,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    """Owner-only: issue a fresh external signing link (invalidates the old one)."""
    signer = signer_db.get_signer(conn, signer_id)
    if signer is None:
        raise HTTPException(status_code=404, detail="signer not found")
    envelope = _envelope_or_404(conn, signer["envelope_id"])
    _assert_owner(envelope, nc)
    if signer["type"] != "external":
        raise HTTPException(status_code=422, detail="not an external signer")
    if signer["status"] == "signed":
        raise HTTPException(status_code=409, detail="signed signer links cannot be reissued")
    if envelope["status"] != "out":
        raise HTTPException(status_code=409, detail="envelope is not out for signing")
    link = issue_external_link(
        conn,
        signer,
        replace_token_hash=signer.get("token_hash"),
    )
    env_db.add_audit_event(
        conn, envelope["id"], _actor(nc), "signer.link_reissued", {"signer_id": signer_id}
    )
    conn.commit()
    link["mail_status"] = _record_external_mail(
        conn,
        envelope,
        signer,
        kind="reminder",
        path=link["path"],
    )
    return link


@router.delete("/signers/{signer_id}/receipt", status_code=204)
def revoke_receipt(
    signer_id: int,
    conn: sqlite3.Connection = Depends(get_db),
    nc: NextcloudApp = Depends(nc_app),
):
    """Owner-only: revoke an external signer's read-only receipt link."""
    signer = signer_db.get_signer(conn, signer_id)
    if signer is None:
        raise HTTPException(status_code=404, detail="signer not found")
    envelope = _envelope_or_404(conn, signer["envelope_id"])
    _assert_owner(envelope, nc)
    if signer["type"] != "external" or signer["status"] != "signed":
        raise HTTPException(status_code=409, detail="signer has no completed external receipt")
    signer_db.revoke_receipt_token(conn, signer_id)
    env_db.add_audit_event(
        conn,
        envelope["id"],
        _actor(nc),
        "signer.receipt_revoked",
        {"signer_id": signer_id},
    )
    conn.commit()
    return Response(status_code=204)
