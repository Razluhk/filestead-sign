"""In-process route tests for the FastAPI layer.

Emphasis on authorization, state guards and wiring - the deep signing
logic is covered by test_core_signing / test_signing_guards, the live
end-to-end path by the deployment walkthrough in docs/INSTALL.md.
"""

from __future__ import annotations

import base64
import json
import re
import sqlite3
from io import BytesIO

import pytest
from fastapi import HTTPException
from fpdf import FPDF
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, NumberObject, RectangleObject

from filestead_sign.api import SignRequest, _decode_signature_image, _safe_upload_name
from filestead_sign.core import privacy_review

# 1x1 PNG, reused as a drawn/uploaded signature image.
DOT_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
PUBLIC_PRIVACY_HEADERS = {
    "cache-control": "no-store",
    "pragma": "no-cache",
    "referrer-policy": "no-referrer",
    "x-robots-tag": "noindex, nofollow, noarchive",
}


def pdf_bytes(pages: int = 1) -> bytes:
    pdf = FPDF(unit="pt", format="A4")
    pdf.set_font("helvetica", size=14)
    for i in range(pages):
        pdf.add_page()
        pdf.cell(0, 20, f"route test page {i + 1}")
    return bytes(pdf.output())


def rotated_pdf_bytes(rotation: int = 90) -> bytes:
    reader = PdfReader(BytesIO(pdf_bytes()))
    reader.pages[0].rotate(rotation)
    output = BytesIO()
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    writer.write(output)
    return output.getvalue()


def pdf_with_page_geometry(
    *, user_unit: int = 1, crop_offset: int = 0, media_offset: int = 0
) -> bytes:
    reader = PdfReader(BytesIO(pdf_bytes()))
    page = reader.pages[0]
    page[NameObject("/UserUnit")] = NumberObject(user_unit)
    if media_offset:
        page.mediabox = RectangleObject(
            [
                media_offset,
                media_offset,
                float(page.mediabox.right) + media_offset,
                float(page.mediabox.top) + media_offset,
            ]
        )
        page.cropbox = RectangleObject(page.mediabox)
    if crop_offset:
        page.cropbox = RectangleObject(
            [
                crop_offset,
                crop_offset,
                float(page.mediabox.right),
                float(page.mediabox.top),
            ]
        )
    output = BytesIO()
    writer = PdfWriter()
    writer.add_page(page)
    writer.write(output)
    return output.getvalue()


def many_page_pdf(page_count: int) -> bytes:
    output = BytesIO()
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=595, height=842)
    writer.write(output)
    return output.getvalue()


def oversized_page_pdf() -> bytes:
    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=7000, height=7000)
    writer.write(output)
    return output.getvalue()


def as_user(api, uid: str) -> None:
    api.state["user"] = uid


def upload_pdf(api, envelope_id: int, pages: int = 1):
    return api.client.post(
        f"/api/v1/envelopes/{envelope_id}/documents",
        files={"file": ("contract.pdf", pdf_bytes(pages), "application/pdf")},
    )


def assert_public_privacy_headers(response) -> None:
    for name, expected in PUBLIC_PRIVACY_HEADERS.items():
        assert response.headers.get(name) == expected


def mark_external_email_verified(api, signer_id: int) -> None:
    conn = sqlite3.connect(api.db_path)
    conn.execute(
        "UPDATE signer SET email_verified_at = '2026-01-01T00:00:00Z' WHERE id = ?",
        (signer_id,),
    )
    conn.commit()
    conn.close()


def signing_path_from_mail(api, recipient: str) -> str:
    body = next(body for to, _subject, body in reversed(api.mailbox) if to == recipient)
    match = re.search(
        r"https?://[^/\s]+(/index\.php/apps/app_api/proxy/filestead_sign/s/[^\s]+)",
        body,
    )
    assert match is not None
    return match.group(1).split("/filestead_sign", 1)[1]


def make_ready_envelope(api, *, external: bool = False) -> dict:
    """Draft envelope with one document, one signer and a signature field."""
    env = api.client.post("/api/v1/envelopes", json={"title": "Route"}).json()
    doc = upload_pdf(api, env["id"]).json()
    if external:
        signer = api.client.post(
            f"/api/v1/envelopes/{env['id']}/signers",
            json={"type": "external", "display_name": "Erika", "email": "e@example.org"},
        ).json()
    else:
        signer = api.client.post(
            f"/api/v1/envelopes/{env['id']}/signers",
            json={"type": "nc_user", "display_name": "Admin", "nc_uid": "admin"},
        ).json()
    api.client.put(
        f"/api/v1/documents/{doc['id']}/fields",
        json=[
            {
                "page": 0,
                "x": 72,
                "y": 500,
                "w": 180,
                "h": 60,
                "kind": "signature",
                "signer_id": signer["id"],
            }
        ],
    )
    return {"envelope": env, "document": doc, "signer": signer}


# --------------------------------------------------------------- envelopes


def test_create_and_list_envelope(api):
    created = api.client.post("/api/v1/envelopes", json={"title": "Hallo"})
    assert created.status_code == 201
    assert created.json()["status"] == "draft"
    listed = api.client.get("/api/v1/envelopes").json()
    assert [e["id"] for e in listed] == [created.json()["id"]]


def test_internal_api_fails_closed_without_authenticated_actor(api):
    api.state["user"] = ""
    response = api.client.get("/api/v1/envelopes")
    assert response.status_code == 401


def test_create_rejects_empty_title(api):
    assert api.client.post("/api/v1/envelopes", json={"title": ""}).status_code == 422
    assert api.client.post("/api/v1/envelopes", json={"title": "   "}).status_code == 422


def test_list_is_scoped_to_the_caller(api):
    api.client.post("/api/v1/envelopes", json={"title": "Mine"})
    as_user(api, "mallory")
    assert api.client.get("/api/v1/envelopes").json() == []


def test_detail_404_and_403(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    assert api.client.get("/api/v1/envelopes/99999").status_code == 404
    as_user(api, "mallory")
    assert api.client.get(f"/api/v1/envelopes/{env['id']}").status_code == 403


def test_detail_lists_documents_and_signers(api):
    ready = make_ready_envelope(api)
    detail = api.client.get(f"/api/v1/envelopes/{ready['envelope']['id']}").json()
    assert len(detail["documents"]) == 1
    assert len(detail["documents"][0]["fields"]) == 1
    assert len(detail["signers"]) == 1


def test_detail_never_exposes_signer_credentials_or_claim_state(api):
    ready = make_ready_envelope(api, external=True)
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")

    signer = api.client.get(f"/api/v1/envelopes/{ready['envelope']['id']}").json()["signers"][0]

    assert signer["email"] == "e@example.org"  # owner may see contact data
    assert {
        "token_hash",
        "token_expires_at",
        "claimed_at",
        "claim_token",
    }.isdisjoint(signer)


def test_non_owner_detail_hides_other_signers_contact_data(api):
    envelope = api.client.post("/api/v1/envelopes", json={"title": "Scoped contacts"}).json()
    document = upload_pdf(api, envelope["id"]).json()
    alice = api.client.post(
        f"/api/v1/envelopes/{envelope['id']}/signers",
        json={"type": "nc_user", "display_name": "Alice", "nc_uid": "alice"},
    ).json()
    bob = api.client.post(
        f"/api/v1/envelopes/{envelope['id']}/signers",
        json={"type": "nc_user", "display_name": "Bob", "nc_uid": "bob"},
    ).json()
    external = api.client.post(
        f"/api/v1/envelopes/{envelope['id']}/signers",
        json={
            "type": "external",
            "display_name": "External",
            "email": "external@example.org",
        },
    ).json()
    api.client.put(
        f"/api/v1/documents/{document['id']}/fields",
        json=[
            {
                "page": 0,
                "x": 10 + index * 100,
                "y": 500,
                "w": 80,
                "h": 40,
                "kind": "signature",
                "signer_id": signer["id"],
            }
            for index, signer in enumerate((alice, bob, external))
        ],
    )
    assert api.client.post(f"/api/v1/envelopes/{envelope['id']}/send").status_code == 200

    as_user(api, "alice")
    signers = {
        signer["id"]: signer
        for signer in api.client.get(f"/api/v1/envelopes/{envelope['id']}").json()["signers"]
    }

    assert signers[alice["id"]]["nc_uid"] == "alice"
    assert "nc_uid" not in signers[bob["id"]]
    assert "email" not in signers[bob["id"]]
    assert "nc_uid" not in signers[external["id"]]
    assert "email" not in signers[external["id"]]
    for signer in signers.values():
        assert {
            "token_hash",
            "token_expires_at",
            "claimed_at",
            "claim_token",
        }.isdisjoint(signer)


def test_owner_export_is_downloadable_whitelisted_and_owner_only(api):
    ready = make_ready_envelope(api, external=True)
    envelope_id = ready["envelope"]["id"]
    api.client.post(f"/api/v1/envelopes/{envelope_id}/send")

    conn = sqlite3.connect(api.client.app.state.db_path)
    token_hash = conn.execute(
        "SELECT token_hash FROM signer WHERE id = ?", (ready["signer"]["id"],)
    ).fetchone()[0]
    conn.close()

    exported = api.client.get(f"/api/v1/envelopes/{envelope_id}/export")
    assert exported.status_code == 200
    assert exported.headers["cache-control"] == "no-store"
    assert exported.headers["pragma"] == "no-cache"
    assert (
        exported.headers["content-disposition"]
        == f'attachment; filename="filestead-sign-envelope-{envelope_id}-export.json"'
    )
    assert exported.json()["signers"][0]["email"] == "e@example.org"
    serialized = exported.text
    assert token_hash not in serialized
    for forbidden in ("token_hash", "token_expires_at", "claimed_at", "claim_token"):
        assert forbidden not in serialized

    as_user(api, "mallory")
    assert api.client.get(f"/api/v1/envelopes/{envelope_id}/export").status_code == 403


def test_completion_proof_validates_final_pdf_and_minimises_evidence(api):
    ready = make_ready_envelope(api)
    envelope_id = ready["envelope"]["id"]
    assert api.client.get(f"/api/v1/envelopes/{envelope_id}/completion").status_code == 409

    api.client.post(f"/api/v1/envelopes/{envelope_id}/send")
    signed = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
    )
    assert signed.status_code == 200

    completed = api.client.get(f"/api/v1/envelopes/{envelope_id}/completion")
    assert completed.status_code == 200
    assert completed.headers["cache-control"] == "no-store"
    assert completed.headers["pragma"] == "no-cache"
    proof = completed.json()
    assert proof["signature_level"] == "SES"
    assert proof["completed_at"]
    assert proof["validation"]["valid"] is True
    assert proof["validation"]["signature_count"] == 1
    assert proof["signers"] == [
        {
            "id": ready["signer"]["id"],
            "display_name": "Admin",
            "status": "signed",
            "signed_at": proof["signers"][0]["signed_at"],
            "appearance": "typed",
            "cert_fingerprint": proof["signers"][0]["cert_fingerprint"],
        }
    ]
    assert [event["action"] for event in proof["timeline"]] == [
        "envelope.created",
        "envelope.sent",
        "signer.signed",
        "envelope.completed",
    ]
    serialized = completed.text
    for forbidden in ("ip", "user_agent", "email", "nc_uid", "actor", "meta"):
        assert f'"{forbidden}"' not in serialized

    as_user(api, "mallory")
    assert api.client.get(f"/api/v1/envelopes/{envelope_id}/completion").status_code == 403


def test_involved_signer_may_view_completion_proof(api):
    ready = make_ready_envelope(api)
    envelope_id = ready["envelope"]["id"]
    conn = sqlite3.connect(api.client.app.state.db_path)
    conn.execute(
        "UPDATE signer SET nc_uid = 'alice', display_name = 'Alice' WHERE id = ?",
        (ready["signer"]["id"],),
    )
    conn.commit()
    conn.close()
    api.client.post(f"/api/v1/envelopes/{envelope_id}/send")

    as_user(api, "alice")
    api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Alice"},
    )
    assert api.client.get(f"/api/v1/envelopes/{envelope_id}/completion").status_code == 200


# --------------------------------------------------------------- documents


def test_upload_rejects_non_pdf(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    res = api.client.post(
        f"/api/v1/envelopes/{env['id']}/documents",
        files={"file": ("x.pdf", b"not a pdf", "application/pdf")},
    )
    assert res.status_code == 415


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("", "document.pdf"),
        (".", "document.pdf"),
        ("..", "document.pdf"),
        ("../nested/contract.pdf", "contract.pdf"),
        (r"C:\fakepath\contract.pdf", "contract.pdf"),
    ],
)
def test_upload_filename_is_one_safe_path_segment(filename, expected):
    assert _safe_upload_name(filename) == expected


def test_upload_rejects_rotated_pdf_before_storing_it(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    res = api.client.post(
        f"/api/v1/envelopes/{env['id']}/documents",
        files={"file": ("rotated.pdf", rotated_pdf_bytes(), "application/pdf")},
    )

    assert res.status_code == 422
    assert "rotated PDF pages" in res.json()["detail"]
    assert api.files == {}


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(pdf_with_page_geometry(user_unit=2), id="user-unit"),
        pytest.param(pdf_with_page_geometry(crop_offset=10), id="crop-box"),
        pytest.param(pdf_with_page_geometry(media_offset=10), id="media-box-origin"),
    ],
)
def test_upload_rejects_page_geometry_the_editor_cannot_place_safely(api, data):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    response = api.client.post(
        f"/api/v1/envelopes/{env['id']}/documents",
        files={"file": ("geometry.pdf", data, "application/pdf")},
    )

    assert response.status_code == 422
    assert "page geometry" in response.json()["detail"]
    assert api.files == {}


def test_upload_rejects_excessive_page_count(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    response = api.client.post(
        f"/api/v1/envelopes/{env['id']}/documents",
        files={"file": ("many.pdf", many_page_pdf(501), "application/pdf")},
    )

    assert response.status_code == 422
    assert "more than 500 pages" in response.json()["detail"]
    assert api.files == {}


def test_upload_rejects_excessive_page_area(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    response = api.client.post(
        f"/api/v1/envelopes/{env['id']}/documents",
        files={"file": ("huge-page.pdf", oversized_page_pdf(), "application/pdf")},
    )

    assert response.status_code == 422
    assert "dimensions" in response.json()["detail"]
    assert api.files == {}


def test_upload_removes_file_when_database_finalize_fails(api, monkeypatch):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()

    def fail_create(*_args, **_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("filestead_sign.api.doc_db.create_document", fail_create)
    with pytest.raises(RuntimeError, match="database unavailable"):
        upload_pdf(api, env["id"])
    assert api.files == {}


def test_signature_decode_does_not_mutate_global_pillow_limit():
    previous = Image.MAX_IMAGE_PIXELS
    encoded = base64.b64encode(DOT_PNG).decode()

    assert _decode_signature_image(SignRequest(appearance="drawn", image_data=encoded))
    assert Image.MAX_IMAGE_PIXELS == previous


@pytest.mark.parametrize(
    "fill",
    [
        (255, 255, 255, 255),
        (0, 0, 0, 0),
    ],
    ids=["opaque-white", "fully-transparent"],
)
def test_signature_decode_rejects_images_without_visible_ink(fill):
    image = Image.new("RGBA", (64, 32), fill)
    encoded_image = BytesIO()
    image.save(encoded_image, format="PNG")
    payload = SignRequest(
        appearance="image",
        image_data=base64.b64encode(encoded_image.getvalue()).decode(),
    )

    with pytest.raises(HTTPException) as caught:
        _decode_signature_image(payload)

    assert caught.value.status_code == 422
    assert caught.value.detail == "signature image has no visible ink"


def test_upload_requires_owner(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    as_user(api, "mallory")
    assert upload_pdf(api, env["id"]).status_code == 403


def test_assigned_signer_cannot_see_owner_draft(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "Private draft"}).json()
    doc = upload_pdf(api, env["id"]).json()
    api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={"type": "nc_user", "display_name": "Alice", "nc_uid": "alice"},
    )

    as_user(api, "alice")

    assert api.client.get("/api/v1/envelopes").json() == []
    assert api.client.get(f"/api/v1/envelopes/{env['id']}").status_code == 403
    assert api.client.get(f"/api/v1/documents/{doc['id']}/content").status_code == 403


def test_second_document_rejected(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    assert upload_pdf(api, env["id"]).status_code == 201
    assert upload_pdf(api, env["id"]).status_code == 409


def test_content_serves_original_then_signed(api):
    ready = make_ready_envelope(api)
    doc_id = ready["document"]["id"]
    original = api.client.get(f"/api/v1/documents/{doc_id}/content")
    assert original.status_code == 200
    assert original.content.startswith(b"%PDF")


def test_content_rejects_file_changed_outside_filestead_sign(api):
    ready = make_ready_envelope(api)
    api.files[ready["document"]["original_path"]] = b"%PDF-1.7 tampered"

    response = api.client.get(
        f"/api/v1/documents/{ready['document']['id']}/content"
    )

    assert response.status_code == 409


def test_content_is_not_cacheable(api):
    """Regression: the document changes as signers sign, so the content
    endpoint must forbid caching (the NC proxy adds max-age otherwise, and
    a client would keep serving the stale pre-signing PDF - found by hand
    on 2026-07-22)."""
    ready = make_ready_envelope(api)
    doc_id = ready["document"]["id"]
    res = api.client.get(f"/api/v1/documents/{doc_id}/content")
    assert res.headers.get("cache-control") == "no-store"


def test_content_reflects_signed_version(api):
    """The bytes served after signing must be the SIGNED pdf, not the
    original (the stale-cache bug served the original for an hour)."""
    ready = make_ready_envelope(api)
    doc_id = ready["document"]["id"]
    original = api.client.get(f"/api/v1/documents/{doc_id}/content").content
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")
    api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
    )
    after = api.client.get(f"/api/v1/documents/{doc_id}/content").content
    assert len(after) > len(original)  # signature + stamps added
    assert api.client.get(f"/api/v1/documents/{doc_id}/content?original=true").content == original


def test_privacy_review_is_owner_only_non_persistent_and_not_cacheable(api, monkeypatch):
    env = api.client.post("/api/v1/envelopes", json={"title": "Privacy"}).json()
    doc = upload_pdf(api, env["id"]).json()
    captured = {}
    report = {
        "schema_version": 1,
        "scope": "manual_review_only",
        "pages": 1,
        "characters": 20,
        "detected_counts": {"IBAN": 1},
        "detected": [{"page": 1, "type": "IBAN", "start": 2, "end": 8}],
        "review_counts": {},
        "review_candidates": [],
        "extraction": {
            "method": "embedded_pdf_text_only",
            "pages": 1,
            "pages_with_text": 1,
            "pages_without_text": 0,
            "complete_for_image_only_pages": False,
        },
    }

    def fake_review(pdf):
        captured["pdf"] = pdf
        return report

    monkeypatch.setattr("filestead_sign.api.core_privacy_review.review_pdf", fake_review)

    response = api.client.post(f"/api/v1/documents/{doc['id']}/privacy-review")

    assert response.status_code == 200
    assert response.json() == report
    assert response.headers["cache-control"] == "no-store"
    assert captured["pdf"].startswith(b"%PDF")

    as_user(api, "mallory")
    assert api.client.post(f"/api/v1/documents/{doc['id']}/privacy-review").status_code == 403


def test_privacy_review_requires_a_draft(api, monkeypatch):
    ready = make_ready_envelope(api)
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")
    monkeypatch.setattr(
        "filestead_sign.api.core_privacy_review.review_pdf",
        lambda _pdf: {},
    )

    response = api.client.post(f"/api/v1/documents/{ready['document']['id']}/privacy-review")

    assert response.status_code == 409


def test_privacy_review_helper_failure_is_a_safe_503(api, monkeypatch):
    env = api.client.post("/api/v1/envelopes", json={"title": "Privacy"}).json()
    doc = upload_pdf(api, env["id"]).json()

    def unavailable(_pdf):
        raise privacy_review.PrivacyReviewError("internal endpoint detail")

    monkeypatch.setattr(
        "filestead_sign.api.core_privacy_review.review_pdf",
        unavailable,
    )

    response = api.client.post(f"/api/v1/documents/{doc['id']}/privacy-review")

    assert response.status_code == 503
    assert response.json()["detail"] == "Datenschutz-Check ist vorübergehend nicht verfügbar"
    assert "internal endpoint detail" not in response.text


# ------------------------------------------------------------------ fields


def test_fields_reject_unknown_signer(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    doc = upload_pdf(api, env["id"]).json()
    res = api.client.put(
        f"/api/v1/documents/{doc['id']}/fields",
        json=[{"page": 0, "x": 1, "y": 1, "w": 10, "h": 10, "signer_id": 4242}],
    )
    assert res.status_code == 422


def test_fields_reject_page_out_of_range(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    doc = upload_pdf(api, env["id"], pages=1).json()
    res = api.client.put(
        f"/api/v1/documents/{doc['id']}/fields",
        json=[{"page": 5, "x": 1, "y": 1, "w": 10, "h": 10}],
    )
    assert res.status_code == 422


def test_fields_reject_negative_or_page_exceeding_rectangles(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "Bounds"}).json()
    doc = upload_pdf(api, env["id"], pages=1).json()

    negative = api.client.put(
        f"/api/v1/documents/{doc['id']}/fields",
        json=[{"page": 0, "x": -1, "y": 1, "w": 10, "h": 10}],
    )
    assert negative.status_code == 422

    oversized = api.client.put(
        f"/api/v1/documents/{doc['id']}/fields",
        json=[{"page": 0, "x": 1, "y": 1, "w": 1_000_000, "h": 10}],
    )
    assert oversized.status_code == 422


def test_fields_reject_unbounded_bulk_replacement(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "Field cap"}).json()
    doc = upload_pdf(api, env["id"]).json()
    field = {"page": 0, "x": 1, "y": 1, "w": 10, "h": 10}

    response = api.client.put(
        f"/api/v1/documents/{doc['id']}/fields",
        json=[field] * 1_001,
    )

    assert response.status_code == 422


# ------------------------------------------------------------------ signers


def test_add_signer_validation(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    blank_name = api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={"type": "nc_user", "display_name": "   ", "nc_uid": "admin"},
    )
    assert blank_name.status_code == 422
    missing_uid = api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={"type": "nc_user", "display_name": "No UID"},
    )
    assert missing_uid.status_code == 422
    no_email = api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={"type": "external", "display_name": "No mail"},
    )
    assert no_email.status_code == 422

    too_long_email = api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={
            "type": "external",
            "display_name": "Long mail",
            "email": "a" * 321,
        },
    )
    assert too_long_email.status_code == 422
    whitespace_email = api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={
            "type": "external",
            "display_name": "Whitespace mail",
            "email": "person @example.org",
        },
    )
    assert whitespace_email.status_code == 422
    multiple_recipient_email = api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={
            "type": "external",
            "display_name": "Multiple recipients",
            "email": "person@example.org,local-recipient",
        },
    )
    assert multiple_recipient_email.status_code == 422
    too_long_uid = api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={
            "type": "nc_user",
            "display_name": "Long UID",
            "nc_uid": "u" * 256,
        },
    )
    assert too_long_uid.status_code == 422
    blank_uid = api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={"type": "nc_user", "display_name": "Blank UID", "nc_uid": "   "},
    )
    assert blank_uid.status_code == 422
    negative_order = api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={
            "type": "nc_user",
            "display_name": "Negative order",
            "nc_uid": "admin",
            "order_index": -1,
        },
    )
    assert negative_order.status_code == 422


def test_delete_signer(api):
    ready = make_ready_envelope(api)
    sid = ready["signer"]["id"]
    assert api.client.delete(f"/api/v1/signers/{sid}").status_code == 204
    detail = api.client.get(f"/api/v1/envelopes/{ready['envelope']['id']}").json()
    assert detail["signers"] == []


def test_signer_audit_metadata_does_not_duplicate_display_name(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    signer = api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={
            "type": "external",
            "display_name": "Private label",
            "email": "private@example.org",
        },
    ).json()
    assert api.client.delete(f"/api/v1/signers/{signer['id']}").status_code == 204

    conn = sqlite3.connect(api.client.app.state.db_path)
    rows = conn.execute(
        "SELECT action, meta_json FROM audit_event "
        "WHERE action IN ('signer.added', 'signer.removed') ORDER BY id"
    ).fetchall()
    conn.close()

    assert [row[0] for row in rows] == ["signer.added", "signer.removed"]
    for _action, meta_json in rows:
        meta = json.loads(meta_json)
        assert "display_name" not in meta
        assert meta["signer_id"] == signer["id"]


# --------------------------------------------------------------------- send


def test_send_requires_document_and_signer(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    assert api.client.post(f"/api/v1/envelopes/{env['id']}/send").status_code == 422
    upload_pdf(api, env["id"])
    assert api.client.post(f"/api/v1/envelopes/{env['id']}/send").status_code == 422


def test_send_requires_signature_field_per_signer(api):
    env = api.client.post("/api/v1/envelopes", json={"title": "X"}).json()
    upload_pdf(api, env["id"])
    api.client.post(
        f"/api/v1/envelopes/{env['id']}/signers",
        json={"type": "nc_user", "display_name": "Admin", "nc_uid": "admin"},
    )
    res = api.client.post(f"/api/v1/envelopes/{env['id']}/send")
    assert res.status_code == 422


def test_send_rejects_fields_left_unassigned_after_signer_deletion(api):
    ready = make_ready_envelope(api)
    removed = api.client.post(
        f"/api/v1/envelopes/{ready['envelope']['id']}/signers",
        json={"type": "nc_user", "display_name": "Removed", "nc_uid": "removed"},
    ).json()
    api.client.put(
        f"/api/v1/documents/{ready['document']['id']}/fields",
        json=[
            {
                "page": 0,
                "x": 72,
                "y": 500,
                "w": 180,
                "h": 60,
                "kind": "signature",
                "signer_id": ready["signer"]["id"],
            },
            {
                "page": 0,
                "x": 300,
                "y": 500,
                "w": 180,
                "h": 60,
                "kind": "signature",
                "signer_id": removed["id"],
            },
        ],
    )
    assert api.client.delete(f"/api/v1/signers/{removed['id']}").status_code == 204

    response = api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")

    assert response.status_code == 422
    assert response.json()["detail"] == "every field must be assigned to a signer"
    detail = api.client.get(f"/api/v1/envelopes/{ready['envelope']['id']}").json()
    assert detail["status"] == "draft"
    assert any(field["signer_id"] is None for field in detail["documents"][0]["fields"])


def test_send_moves_to_out_and_returns_external_links(api):
    ready = make_ready_envelope(api, external=True)
    res = api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "out"
    assert len(body["external_links"]) == 1
    assert "/s/" in body["external_links"][0]["path"]


def test_send_rejects_document_changed_after_upload(api):
    ready = make_ready_envelope(api, external=True)
    api.files[ready["document"]["original_path"]] = b"%PDF-1.7 modified"

    response = api.client.post(
        f"/api/v1/envelopes/{ready['envelope']['id']}/send"
    )

    assert response.status_code == 409
    detail = api.client.get(
        f"/api/v1/envelopes/{ready['envelope']['id']}"
    ).json()
    assert detail["status"] == "draft"
    assert api.mailbox == []


def test_upload_forbidden_after_send(api):
    ready = make_ready_envelope(api)
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")
    assert upload_pdf(api, ready["envelope"]["id"]).status_code == 409


# --------------------------------------------------------------- inbox/sign


def test_inbox_and_internal_sign_completes(api):
    ready = make_ready_envelope(api)
    eid = ready["envelope"]["id"]
    api.client.post(f"/api/v1/envelopes/{eid}/send")

    inbox = api.client.get("/api/v1/inbox").json()
    assert any(i["envelope_id"] == eid for i in inbox)

    signed = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
    )
    assert signed.status_code == 200
    assert signed.json()["status"] == "done"
    assert api.client.get("/api/v1/inbox").json() == []


@pytest.mark.parametrize("typed_name", [None, "", "   ", "Alice\nBob"])
def test_typed_sign_requires_an_explicit_single_line_name(api, typed_name):
    ready = make_ready_envelope(api)
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")

    response = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": typed_name},
    )

    assert response.status_code == 422
    conn = sqlite3.connect(api.db_path)
    signer_status = conn.execute(
        "SELECT status FROM signer WHERE id = ?", (ready["signer"]["id"],)
    ).fetchone()[0]
    signature_count = conn.execute("SELECT COUNT(*) FROM signature").fetchone()[0]
    conn.close()
    assert signer_status == "notified"
    assert signature_count == 0


def test_sign_rejects_foreign_task(api):
    ready = make_ready_envelope(api)
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")
    as_user(api, "mallory")
    res = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "M"},
    )
    assert res.status_code == 403


def test_sign_rejects_before_send(api):
    ready = make_ready_envelope(api)
    res = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
    )
    assert res.status_code == 409


def test_sign_image_requires_png(api):
    ready = make_ready_envelope(api)
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")
    res = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "drawn", "image_data": base64.b64encode(b"nope").decode()},
    )
    assert res.status_code == 415


def test_signature_evidence_is_disabled_by_default(api, monkeypatch):
    monkeypatch.delenv("FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE", raising=False)
    ready = make_ready_envelope(api)
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")

    signed = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
        headers={"user-agent": "identifying-client/1.0"},
    )
    assert signed.status_code == 200

    conn = sqlite3.connect(api.client.app.state.db_path)
    evidence = conn.execute("SELECT ip, user_agent FROM signature").fetchone()
    conn.close()
    assert evidence == (None, None)


def test_signature_evidence_is_opt_in_and_user_agent_is_bounded(api, monkeypatch):
    monkeypatch.setenv("FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE", "1")
    monkeypatch.setattr("filestead_sign.api.TRUST_FORWARDED_FOR", False)
    ready = make_ready_envelope(api)
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")

    signed = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
        headers={"user-agent": "u" * 700},
    )
    assert signed.status_code == 200

    conn = sqlite3.connect(api.client.app.state.db_path)
    evidence = conn.execute("SELECT ip, user_agent FROM signature").fetchone()
    conn.close()
    assert evidence == ("testclient", "u" * 512)


# ---------------------------------------------------------- decline / void


def test_decline_current_signer_stops_envelope(api):
    ready = make_ready_envelope(api)
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")
    res = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/decline", json={"reason": "nein"}
    )
    assert res.status_code == 200
    assert res.json()["status"] == "declined"


def test_void_requires_owner_and_sent_state(api):
    ready = make_ready_envelope(api)
    eid = ready["envelope"]["id"]
    assert api.client.post(f"/api/v1/envelopes/{eid}/void").status_code == 409  # draft
    api.client.post(f"/api/v1/envelopes/{eid}/send")
    as_user(api, "mallory")
    assert api.client.post(f"/api/v1/envelopes/{eid}/void").status_code == 403
    as_user(api, "admin")
    assert api.client.post(f"/api/v1/envelopes/{eid}/void").json()["status"] == "void"


def test_regenerate_link_only_for_external(api):
    internal = make_ready_envelope(api)
    api.client.post(f"/api/v1/envelopes/{internal['envelope']['id']}/send")
    res = api.client.post(f"/api/v1/signers/{internal['signer']['id']}/link")
    assert res.status_code == 422  # not an external signer


def test_sign_refused_after_void(api):
    """Coordinated state machine: once voided, signing is refused (not out)."""
    ready = make_ready_envelope(api)
    eid = ready["envelope"]["id"]
    api.client.post(f"/api/v1/envelopes/{eid}/send")
    assert api.client.post(f"/api/v1/envelopes/{eid}/void").json()["status"] == "void"
    res = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
    )
    assert res.status_code == 409


def test_void_refused_after_done(api):
    """A completed envelope cannot be voided (CAS off 'out' fails)."""
    ready = make_ready_envelope(api)
    eid = ready["envelope"]["id"]
    api.client.post(f"/api/v1/envelopes/{eid}/send")
    api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
    )
    assert api.client.post(f"/api/v1/envelopes/{eid}/void").status_code == 409


def test_signed_document_uses_immutable_round_path(api):
    """P1-03: the signed file path is versioned per round, not a single
    overwritten .signed.pdf."""
    ready = make_ready_envelope(api)
    eid = ready["envelope"]["id"]
    api.client.post(f"/api/v1/envelopes/{eid}/send")
    api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
    )
    signed_paths = [p for p in api.files if p.endswith(".pdf") and ".signed." in p]
    assert any(re.search(r"\.signed\.1\.[A-Za-z0-9_-]{12}\.pdf$", p) for p in signed_paths)


def test_failed_signing_finalize_removes_uncommitted_round(api, monkeypatch):
    ready = make_ready_envelope(api)
    eid = ready["envelope"]["id"]
    api.client.post(f"/api/v1/envelopes/{eid}/send")
    monkeypatch.setattr("filestead_sign.api.signer_db.mark_signed_if_current", lambda *_args: False)

    response = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
    )

    assert response.status_code == 409
    assert not [path for path in api.files if ".signed." in path]


# -------------------------------------------------------------- validation


def test_validate_reports_signed_document(api):
    ready = make_ready_envelope(api)
    doc_id = ready["document"]["id"]
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")
    api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={"appearance": "typed", "typed_name": "Admin"},
    )
    signed = api.client.get(f"/api/v1/documents/{doc_id}/content").content
    report = api.client.post(
        "/api/v1/validate", files={"file": ("s.pdf", signed, "application/pdf")}
    ).json()
    assert report["valid"] is True
    assert len(report["signatures"]) == 1


def test_validate_unsigned_is_not_valid(api):
    report = api.client.post(
        "/api/v1/validate", files={"file": ("u.pdf", pdf_bytes(), "application/pdf")}
    ).json()
    assert report["valid"] is False
    assert report["signatures"] == []


# ------------------------------------------------------------ public routes


def external_link_path(api) -> tuple[dict, str]:
    ready = make_ready_envelope(api, external=True)
    body = api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send").json()
    # strip the NC proxy prefix; the router is mounted at /s in the test app
    path = body["external_links"][0]["path"].split("/filestead_sign", 1)[1]
    return ready, path


def external_links_for_two_signers(api) -> tuple[dict, list[str]]:
    envelope = api.client.post("/api/v1/envelopes", json={"title": "Two external signers"}).json()
    document = upload_pdf(api, envelope["id"]).json()
    signers = [
        api.client.post(
            f"/api/v1/envelopes/{envelope['id']}/signers",
            json={
                "type": "external",
                "display_name": f"External {index + 1}",
                "email": f"external{index + 1}@example.org",
                "order_index": index,
            },
        ).json()
        for index in range(2)
    ]
    api.client.put(
        f"/api/v1/documents/{document['id']}/fields",
        json=[
            {
                "page": 0,
                "x": 40 + index * 220,
                "y": 500,
                "w": 180,
                "h": 60,
                "kind": "signature",
                "signer_id": signer["id"],
            }
            for index, signer in enumerate(signers)
        ],
    )
    sent = api.client.post(f"/api/v1/envelopes/{envelope['id']}/send").json()
    paths_by_signer = {
        link["signer_id"]: link["path"].split("/filestead_sign", 1)[1] for link in sent["external_links"]
    }
    return (
        {"envelope": envelope, "document": document, "signers": signers},
        [paths_by_signer[signer["id"]] for signer in signers],
    )


def test_public_data_unknown_token_404(api):
    response = api.client.get("/s/nonsense/data")
    assert response.status_code == 404
    assert_public_privacy_headers(response)


def test_public_small_json_route_rejects_oversized_body_before_token_lookup(api):
    response = api.client.post(
        "/s/nonsense/verification/confirm",
        content=b"x" * (64 * 1024 + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert_public_privacy_headers(response)


def test_public_flow_anonymous_sign(api):
    ready, path = external_link_path(api)
    data = api.client.get(f"{path}/data").json()
    assert data["my_turn"] is False
    assert data["turn_ready"] is True
    assert data["email_verified"] is False
    assert data["masked_email"] == "e***@example.org"
    assert api.client.get(f"{path}/content").status_code == 403
    assert (
        api.client.post(
            f"{path}/sign",
            json={"appearance": "typed", "typed_name": "Erika", "consent": True},
        ).status_code
        == 403
    )
    code_sent = api.client.post(f"{path}/verification/request", json={})
    assert code_sent.status_code == 200
    code_match = re.search(r"\n\n(\d{6})\n\n", api.mailbox[-1][2])
    assert code_match is not None
    assert (
        api.client.post(f"{path}/verification/confirm", json={"code": "000000"}).status_code
        == 422
    )
    verified = api.client.post(
        f"{path}/verification/confirm", json={"code": code_match.group(1)}
    )
    assert verified.status_code == 200
    upgraded_path = verified.json()["path"].split("/filestead_sign", 1)[1]
    assert upgraded_path != path
    assert api.client.get(f"{path}/data").status_code == 404
    path = upgraded_path
    data = api.client.get(f"{path}/data").json()
    assert data["my_turn"] is True
    assert data["email_verified"] is True
    content = api.client.get(f"{path}/content")
    assert content.status_code == 200 and content.content.startswith(b"%PDF")
    assert_public_privacy_headers(content)
    without_consent = api.client.post(
        f"{path}/sign",
        json={"appearance": "typed", "typed_name": "Erika", "consent": False},
    )
    assert without_consent.status_code == 422

    signed = api.client.post(
        f"{path}/sign",
        json={"appearance": "typed", "typed_name": "Erika", "consent": True},
    )
    assert signed.status_code == 200
    assert_public_privacy_headers(signed)
    receipt_path = signed.json()["receipt_path"].split("/filestead_sign", 1)[1]
    assert signed.json()["completed"] is True
    revoked = api.client.get(f"{path}/data")
    assert revoked.status_code == 404
    assert_public_privacy_headers(revoked)

    receipt = api.client.get(f"{receipt_path}/data")
    assert receipt.status_code == 200
    assert_public_privacy_headers(receipt)
    receipt_data = receipt.json()
    assert receipt_data["completed"] is True
    assert receipt_data["final_document_available"] is True
    assert receipt_data["signature_level"] == "SES"
    assert receipt_data["remaining_signers"] == 0

    final_pdf = api.client.get(f"{receipt_path}/content")
    assert final_pdf.status_code == 200
    assert final_pdf.content.startswith(b"%PDF")
    proof = api.client.get(f"{receipt_path}/proof")
    assert proof.status_code == 200
    assert proof.json()["validation"]["valid"] is True
    assert proof.json()["validation"]["signature_count"] == 1
    serialized_proof = proof.text
    for forbidden in ("ip", "user_agent", "token_hash", "receipt_token_hash", "claim_token"):
        assert f'"{forbidden}":' not in serialized_proof

    conn = sqlite3.connect(api.client.app.state.db_path)
    conn.row_factory = sqlite3.Row
    event = conn.execute(
        "SELECT actor, meta_json FROM audit_event WHERE action = 'signer.signed'"
    ).fetchone()
    conn.close()
    assert event["actor"] == f"external-signer:{ready['signer']['id']}"
    assert json.loads(event["meta_json"])["consent_version"] == "electronic-signature-v1"

    completion_body = next(
        body
        for to, subject, body in api.mailbox
        if to == "e@example.org" and subject.startswith("Signaturvorgang abgeschlossen")
    )
    completion_match = re.search(
        r"https?://[^/\s]+(/index\.php/apps/app_api/proxy/filestead_sign/s/receipt/[^\s]+)",
        completion_body,
    )
    assert completion_match is not None
    completion_path = completion_match.group(1).split("/filestead_sign", 1)[1]
    assert api.client.get(f"{completion_path}/content").status_code == 200

    revoked_receipt = api.client.delete(
        f"/api/v1/signers/{ready['signer']['id']}/receipt"
    )
    assert revoked_receipt.status_code == 204
    assert api.client.get(f"{receipt_path}/data").status_code == 404
    assert api.client.get(f"{completion_path}/data").status_code == 404


def test_verification_code_rate_limit_attempt_cap_and_mail_failure(api, monkeypatch):
    ready, path = external_link_path(api)
    assert api.client.post(f"{path}/verification/request", json={}).status_code == 200
    assert api.client.post(f"{path}/verification/request", json={}).status_code == 429
    generated = re.search(r"\n\n(\d{6})\n\n", api.mailbox[-1][2])
    assert generated is not None
    wrong_code = "000000" if generated.group(1) != "000000" else "000001"
    for _ in range(5):
        invalid = api.client.post(
            f"{path}/verification/confirm", json={"code": wrong_code}
        )
        assert invalid.status_code == 422
    assert (
        api.client.post(f"{path}/verification/confirm", json={"code": wrong_code}).status_code
        == 410
    )

    conn = sqlite3.connect(api.db_path)
    conn.execute(
        """UPDATE signer
           SET verification_code_sent_at = NULL, verification_code_hash = NULL,
               verification_code_expires_at = NULL
           WHERE id = ?""",
        (ready["signer"]["id"],),
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr("filestead_sign.delivery.send_text_email", lambda *_args: "failed")
    unavailable = api.client.post(f"{path}/verification/request", json={})
    assert unavailable.status_code == 503
    conn = sqlite3.connect(api.db_path)
    row = conn.execute(
        "SELECT verification_code_hash, last_mail_status FROM signer WHERE id = ?",
        (ready["signer"]["id"],),
    ).fetchone()
    conn.close()
    assert row == (None, "failed")


def test_sent_verification_code_survives_bookkeeping_failure(api, monkeypatch):
    _ready, path = external_link_path(api)

    def fail_status(*_args, **_kwargs):
        raise sqlite3.OperationalError("database busy")

    monkeypatch.setattr("filestead_sign.api.public.signer_db.record_mail_status", fail_status)
    requested = api.client.post(f"{path}/verification/request", json={})

    assert requested.status_code == 200
    generated = re.search(r"\n\n(\d{6})\n\n", api.mailbox[-1][2])
    assert generated is not None
    confirmed = api.client.post(
        f"{path}/verification/confirm", json={"code": generated.group(1)}
    )
    assert confirmed.status_code == 200
    upgraded_path = confirmed.json()["path"].split("/filestead_sign", 1)[1]
    assert api.client.get(f"{path}/data").status_code == 404
    assert api.client.get(f"{upgraded_path}/data").json()["email_verified"] is True


def test_public_content_rejects_file_changed_after_send(api):
    ready, path = external_link_path(api)
    mark_external_email_verified(api, ready["signer"]["id"])
    api.files[ready["document"]["original_path"]] = b"%PDF-1.7 tampered"

    assert api.client.get(f"{path}/content").status_code == 409


def test_reissued_link_sends_mail_and_requires_fresh_verification(api):
    ready, path = external_link_path(api)
    mark_external_email_verified(api, ready["signer"]["id"])
    assert api.client.get(f"{path}/content").status_code == 200
    reissued = api.client.post(f"/api/v1/signers/{ready['signer']['id']}/link")
    assert reissued.status_code == 200
    assert reissued.json()["mail_status"] == "sent"
    new_path = reissued.json()["path"].split("/filestead_sign", 1)[1]
    assert api.client.get(f"{path}/data").status_code == 404
    new_data = api.client.get(f"{new_path}/data").json()
    assert new_data["email_verified"] is False
    assert api.client.get(f"{new_path}/content").status_code == 403


def test_future_external_signer_cannot_receive_a_doomed_reminder_link(api):
    ready, paths = external_links_for_two_signers(api)
    mail_count = len(api.mailbox)

    too_early = api.client.post(
        f"/api/v1/signers/{ready['signers'][1]['id']}/link"
    )

    assert too_early.status_code == 409
    assert len(api.mailbox) == mail_count
    assert api.client.get(f"{paths[1]}/data").status_code == 200

    mark_external_email_verified(api, ready["signers"][0]["id"])
    first_sign = api.client.post(
        f"{paths[0]}/sign",
        json={"appearance": "typed", "typed_name": "First", "consent": True},
    )
    assert first_sign.status_code == 200
    assert api.client.get(f"{paths[1]}/data").status_code == 404
    assert signing_path_from_mail(api, "external2@example.org") != paths[1]


def test_mail_bookkeeping_failure_does_not_mask_committed_signature(api, monkeypatch):
    ready, path = external_link_path(api)
    mark_external_email_verified(api, ready["signer"]["id"])

    def fail_status(*_args, **_kwargs):
        raise sqlite3.OperationalError("database busy")

    monkeypatch.setattr("filestead_sign.api.signer_db.record_mail_status", fail_status)
    response = api.client.post(
        f"{path}/sign",
        json={"appearance": "typed", "typed_name": "Erika", "consent": True},
    )

    assert response.status_code == 200
    conn = sqlite3.connect(api.db_path)
    assert conn.execute(
        "SELECT status FROM envelope WHERE id = ?", (ready["envelope"]["id"],)
    ).fetchone()[0] == "done"
    conn.close()


def test_earlier_external_link_cannot_read_later_document_revisions_or_be_reissued(api):
    ready, paths = external_links_for_two_signers(api)
    mark_external_email_verified(api, ready["signers"][0]["id"])

    first_sign = api.client.post(
        f"{paths[0]}/sign",
        json={"appearance": "typed", "typed_name": "First", "consent": True},
    )
    assert first_sign.status_code == 200
    first_receipt = first_sign.json()["receipt_path"].split("/filestead_sign", 1)[1]
    assert api.client.get(f"{paths[0]}/data").status_code == 404
    assert api.client.get(f"{paths[0]}/content").status_code == 404
    assert api.client.post(f"/api/v1/signers/{ready['signers'][0]['id']}/link").status_code == 409
    waiting = api.client.get(f"{first_receipt}/data").json()
    assert waiting["completed"] is False
    assert waiting["remaining_signers"] == 1
    assert waiting["final_document_available"] is False
    assert api.client.get(f"{first_receipt}/content").status_code == 409
    assert api.client.get(f"{first_receipt}/proof").json()["validation"] is None

    assert api.client.get(f"{paths[1]}/content").status_code == 404
    second_path = signing_path_from_mail(api, "external2@example.org")
    mark_external_email_verified(api, ready["signers"][1]["id"])
    assert api.client.get(f"{second_path}/content").status_code == 200
    second_sign = api.client.post(
        f"{second_path}/sign",
        json={"appearance": "typed", "typed_name": "Second", "consent": True},
    )
    assert second_sign.status_code == 200
    second_receipt = second_sign.json()["receipt_path"].split("/filestead_sign", 1)[1]
    assert api.client.get(f"{paths[0]}/content").status_code == 404
    assert api.client.get(f"{second_path}/content").status_code == 404
    assert api.client.get(f"{first_receipt}/data").json()["completed"] is True
    assert api.client.get(f"{first_receipt}/content").status_code == 200
    assert api.client.get(f"{second_receipt}/content").status_code == 200


def test_public_receipt_expiry_and_owner_only_revocation(api):
    ready, path = external_link_path(api)
    mark_external_email_verified(api, ready["signer"]["id"])
    signed = api.client.post(
        f"{path}/sign",
        json={"appearance": "typed", "typed_name": "Erika", "consent": True},
    )
    receipt_path = signed.json()["receipt_path"].split("/filestead_sign", 1)[1]

    as_user(api, "mallory")
    assert (
        api.client.delete(f"/api/v1/signers/{ready['signer']['id']}/receipt").status_code
        == 403
    )

    conn = sqlite3.connect(api.client.app.state.db_path)
    conn.execute(
        "UPDATE signer SET receipt_expires_at = '2000-01-01T00:00:00Z' WHERE id = ?",
        (ready["signer"]["id"],),
    )
    conn.commit()
    conn.close()
    expired = api.client.get(f"{receipt_path}/data")
    assert expired.status_code == 410
    assert_public_privacy_headers(expired)


def test_public_receipt_rejects_final_file_changed_outside_filestead_sign(api):
    ready, path = external_link_path(api)
    mark_external_email_verified(api, ready["signer"]["id"])
    signed = api.client.post(
        f"{path}/sign",
        json={"appearance": "typed", "typed_name": "Erika", "consent": True},
    )
    receipt_path = signed.json()["receipt_path"].split("/filestead_sign", 1)[1]
    conn = sqlite3.connect(api.db_path)
    signed_path = conn.execute(
        "SELECT signed_path FROM document WHERE id = ?",
        (ready["document"]["id"],),
    ).fetchone()[0]
    conn.close()
    api.files[signed_path] = b"%PDF-1.7 tampered"

    assert api.client.get(f"{receipt_path}/content").status_code == 409


def test_public_expired_token_410(api):
    ready, path = external_link_path(api)
    conn = __import__("sqlite3").connect(api.client.app.state.db_path)
    conn.execute(
        "UPDATE signer SET token_expires_at = '2000-01-01T00:00:00Z' WHERE envelope_id = ?",
        (ready["envelope"]["id"],),
    )
    conn.commit()
    conn.close()
    response = api.client.get(f"{path}/data")
    assert response.status_code == 410
    assert_public_privacy_headers(response)


def test_public_decline_stops_envelope(api):
    ready, path = external_link_path(api)
    mark_external_email_verified(api, ready["signer"]["id"])
    res = api.client.post(f"{path}/decline", json={"reason": "kein Interesse"})
    assert res.status_code == 200
    detail = api.client.get(f"/api/v1/envelopes/{ready['envelope']['id']}").json()
    assert detail["status"] == "declined"

    conn = sqlite3.connect(api.client.app.state.db_path)
    actor = conn.execute(
        "SELECT actor FROM audit_event WHERE action = 'signer.declined'"
    ).fetchone()[0]
    conn.close()
    assert actor == f"external-signer:{ready['signer']['id']}"
    assert api.client.get(f"{path}/data").status_code == 404


def test_decline_revokes_all_external_links_for_envelope(api):
    ready, paths = external_links_for_two_signers(api)
    mark_external_email_verified(api, ready["signers"][0]["id"])

    declined = api.client.post(f"{paths[0]}/decline", json={"reason": "No"})

    assert declined.status_code == 200
    assert all(api.client.get(f"{path}/data").status_code == 404 for path in paths)


def test_void_revokes_all_external_links_for_envelope(api):
    ready, paths = external_links_for_two_signers(api)

    voided = api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/void")

    assert voided.status_code == 200
    assert all(api.client.get(f"{path}/data").status_code == 404 for path in paths)
