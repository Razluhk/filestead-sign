"""End-to-end regression tests for the synthetic German document corpus."""

from __future__ import annotations

import hashlib
import re
from io import BytesIO

import pytest
from pypdf import PdfReader

from german_document_corpus import GermanDocumentCase, german_document_cases


CASES = german_document_cases()


def _reader(pdf_bytes: bytes) -> PdfReader:
    return PdfReader(BytesIO(pdf_bytes))


def _geometry(reader: PdfReader) -> list[tuple[float, float, int]]:
    return [
        (
            float(page.mediabox.width),
            float(page.mediabox.height),
            int(page.get("/Rotate", 0)) % 360,
        )
        for page in reader.pages
    ]


def _text(reader: PdfReader) -> list[str]:
    return [" ".join((page.extract_text() or "").split()) for page in reader.pages]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.slug)
def test_corpus_fixture_is_structurally_sound_and_uses_test_placeholders(
    case: GermanDocumentCase,
):
    reader = _reader(case.pdf_bytes)
    extracted = "\n".join(_text(reader))

    assert case.pdf_bytes.startswith(b"%PDF-")
    assert len(reader.pages) == case.expected_pages
    assert reader.metadata is not None
    assert reader.metadata.title == case.title
    assert case.title in extracted
    assert "Synthetisches Testdokument" in extracted
    assert "@" not in extracted
    assert not re.search(r"\bDE\d{20}\b", extracted)
    assert not re.search(r"\b(?:\+49|0049)\s?\d", extracted)


def test_corpus_generation_is_deterministic_and_slugs_are_unique():
    repeated = german_document_cases()

    assert len(CASES) >= 10
    assert len({case.slug for case in CASES}) == len(CASES)
    assert [case.slug for case in repeated] == [case.slug for case in CASES]
    assert [hashlib.sha256(case.pdf_bytes).digest() for case in repeated] == [
        hashlib.sha256(case.pdf_bytes).digest() for case in CASES
    ]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.slug)
def test_german_document_completes_api_signing_and_validation_workflow(
    api,
    case: GermanDocumentCase,
):
    original_reader = _reader(case.pdf_bytes)
    original_geometry = _geometry(original_reader)
    original_text = _text(original_reader)

    envelope_response = api.client.post(
        "/api/v1/envelopes",
        json={"title": f"Korpustest: {case.title}"},
    )
    assert envelope_response.status_code == 201
    envelope = envelope_response.json()

    upload = api.client.post(
        f"/api/v1/envelopes/{envelope['id']}/documents",
        files={
            "file": (
                f"{case.slug}.pdf",
                case.pdf_bytes,
                "application/pdf",
            )
        },
    )
    assert upload.status_code == 201, upload.text
    document = upload.json()
    assert document["page_count"] == case.expected_pages
    assert document["sha256_original"] == hashlib.sha256(case.pdf_bytes).hexdigest()
    assert len(document["page_sizes"]) == case.expected_pages

    original_download = api.client.get(f"/api/v1/documents/{document['id']}/content?original=true")
    assert original_download.status_code == 200
    assert original_download.content == case.pdf_bytes

    first_signer_response = api.client.post(
        f"/api/v1/envelopes/{envelope['id']}/signers",
        json={
            "type": "nc_user",
            "display_name": "[TESTPERSON A]",
            "nc_uid": "admin",
            "order_index": 0,
        },
    )
    assert first_signer_response.status_code == 201
    signers = [first_signer_response.json()]
    if "signature_lines" in case.technical_profile:
        second_signer_response = api.client.post(
            f"/api/v1/envelopes/{envelope['id']}/signers",
            json={
                "type": "nc_user",
                "display_name": "[TESTPERSON B]",
                "nc_uid": "reviewer",
                "order_index": 1,
            },
        )
        assert second_signer_response.status_code == 201
        signers.append(second_signer_response.json())

    page_index = case.expected_pages - 1
    page_width, page_height = document["page_sizes"][page_index]
    field_width = min(180, (page_width - 108) / len(signers))
    field_gap = 36
    fields = api.client.put(
        f"/api/v1/documents/{document['id']}/fields",
        json=[
            {
                "page": page_index,
                "x": 36 + signer_index * (field_width + field_gap),
                "y": 36,
                "w": field_width,
                "h": min(54, page_height - 72),
                "kind": "signature",
                "signer_id": signer["id"],
            }
            for signer_index, signer in enumerate(signers)
        ],
    )
    assert fields.status_code == 200, fields.text

    sent = api.client.post(f"/api/v1/envelopes/{envelope['id']}/send")
    assert sent.status_code == 200, sent.text

    first_signed = api.client.post(
        f"/api/v1/signers/{signers[0]['id']}/sign",
        json={
            "appearance": "typed",
            "typed_name": "[TESTPERSON A]",
        },
    )
    assert first_signed.status_code == 200, first_signed.text
    expected_first_status = "out" if len(signers) == 2 else "done"
    assert first_signed.json()["status"] == expected_first_status

    if len(signers) == 2:
        first_round = api.client.get(f"/api/v1/documents/{document['id']}/content").content
        api.state["user"] = "reviewer"
        second_signed = api.client.post(
            f"/api/v1/signers/{signers[1]['id']}/sign",
            json={
                "appearance": "typed",
                "typed_name": "[TESTPERSON B]",
            },
        )
        assert second_signed.status_code == 200, second_signed.text
        assert second_signed.json()["status"] == "done"
        api.state["user"] = "admin"
    else:
        first_round = None

    signed_download = api.client.get(f"/api/v1/documents/{document['id']}/content")
    assert signed_download.status_code == 200
    assert signed_download.content != case.pdf_bytes

    signed_reader = _reader(signed_download.content)
    assert len(signed_reader.pages) == case.expected_pages
    assert _geometry(signed_reader) == pytest.approx(original_geometry)
    assert _text(signed_reader) == original_text
    assert signed_reader.metadata is not None
    assert signed_reader.metadata.title == case.title
    if first_round is not None:
        assert signed_download.content != first_round

    validation = api.client.post(
        "/api/v1/validate",
        files={"file": (f"{case.slug}.signed.pdf", signed_download.content, "application/pdf")},
    )
    assert validation.status_code == 200, validation.text
    report = validation.json()
    assert report["valid"] is True
    assert len(report["signatures"]) == len(signers)
    assert all(signature["bottom_line"] for signature in report["signatures"])
