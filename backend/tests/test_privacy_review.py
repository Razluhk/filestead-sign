"""Unit tests for the local DSGVO helper bridge."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest
from fpdf import FPDF

from filestead_sign.core import privacy_review


def make_pdf(*pages: str) -> bytes:
    pdf = FPDF(unit="pt", format="A4")
    pdf.set_font("helvetica", size=12)
    for text in pages:
        pdf.add_page()
        pdf.cell(0, 20, text)
    return bytes(pdf.output())


class FakeResponse:
    def __init__(self, payload: dict):
        self.status = 200
        self._body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, limit: int) -> bytes:
        return self._body[:limit]


def valid_helper_response() -> dict:
    page = "synthetic page"
    return {
        "schema_version": 1,
        "scope": privacy_review.EXPECTED_SCOPE,
        "pages": 1,
        "characters": len(page),
        "detected_counts": {"IBAN": 1},
        "detected": [{"page": 1, "type": "IBAN", "start": 0, "end": 4}],
        "review_counts": {},
        "review_candidates": [],
    }


def test_extract_page_text_preserves_page_boundaries():
    pages = privacy_review.extract_page_text(make_pdf("Erste Seite", "Zweite Seite"))

    assert len(pages) == 2
    assert "Erste Seite" in pages[0]
    assert "Zweite Seite" in pages[1]


def test_request_review_sends_text_but_returns_only_validated_spans(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout):
        captured["body"] = request.data
        captured["timeout"] = timeout
        return FakeResponse(valid_helper_response())

    monkeypatch.setattr(privacy_review.urllib.request, "urlopen", fake_urlopen)

    result = privacy_review.request_review(
        ["synthetic page"],
        helper_url="http://helper.internal",
        timeout=2.5,
    )

    assert json.loads(captured["body"]) == {"pages": ["synthetic page"]}
    assert captured["timeout"] == 2.5
    assert result["detected_counts"] == {"IBAN": 1}


@pytest.mark.parametrize(
    "mutation",
    [
        lambda payload: payload.update(schema_version=2),
        lambda payload: payload.update(pages=2),
        lambda payload: payload["detected"][0].update(value="forbidden"),
        lambda payload: payload.update(source="forbidden"),
        lambda payload: payload["detected"][0].update(page=0),
        lambda payload: payload["detected"][0].update(end=100),
        lambda payload: payload.update(detected_counts={"IBAN": -1}),
        lambda payload: payload.update(detected_counts={}),
    ],
)
def test_request_review_rejects_untrusted_helper_shapes(monkeypatch, mutation):
    payload = valid_helper_response()
    mutation(payload)
    monkeypatch.setattr(
        privacy_review.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: FakeResponse(payload),
    )

    with pytest.raises(privacy_review.PrivacyReviewError):
        privacy_review.request_review(["synthetic"], helper_url="http://helper.internal")


def test_request_review_fails_closed_when_helper_is_unavailable(monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(privacy_review.urllib.request, "urlopen", unavailable)

    with pytest.raises(
        privacy_review.PrivacyReviewError,
        match="unavailable",
    ):
        privacy_review.request_review(["synthetic"], helper_url="http://helper.internal")


@pytest.mark.parametrize(
    ("helper_url", "timeout"),
    [
        ("file:///tmp/review", 1),
        ("not-a-url", 1),
        ("http://[", 1),
        ("http://helper.internal:invalid", 1),
        ("http://helper.internal:0", 1),
        ("http://helper.internal:99999", 1),
        ("http://helper.internal\\wrong-host", 1),
        ("http://user:password@helper.internal", 1),
        ("http://helper.internal?target=other", 1),
        ("http://helper.internal", float("nan")),
        ("http://helper.internal", float("inf")),
        ("http://helper.internal", 31),
        ("http://helper.internal", 0),
    ],
)
def test_request_review_rejects_unsafe_configuration(helper_url, timeout):
    with pytest.raises(privacy_review.PrivacyReviewError):
        privacy_review.request_review(
            ["synthetic"],
            helper_url=helper_url,
            timeout=timeout,
        )


def test_review_pdf_reports_incomplete_image_only_pages(monkeypatch):
    monkeypatch.setattr(
        privacy_review,
        "extract_page_text",
        lambda _pdf: ["visible text", ""],
    )
    monkeypatch.setattr(
        privacy_review,
        "request_review",
        lambda pages: {
            "schema_version": 1,
            "pages": len(pages),
            "detected_counts": {},
            "detected": [],
            "review_counts": {},
            "review_candidates": [],
        },
    )

    result = privacy_review.review_pdf(b"%PDF")

    assert result["extraction"] == {
        "method": "embedded_pdf_text_only",
        "pages": 2,
        "pages_with_text": 1,
        "pages_without_text": 1,
        "complete_for_image_only_pages": False,
    }


def test_extract_page_text_rejects_invalid_pdf():
    with pytest.raises(
        privacy_review.PrivacyReviewInputError,
        match="could not be read",
    ):
        privacy_review.extract_page_text(io.BytesIO(b"not a pdf").read())
