"""Local bridge from PDF text layers to the DSGVO review helper.

The helper runs in a separate container on the same private network. This
module never logs or stores extracted page text. Returned results contain only
page-local spans, entity types, counts, and review reasons.
"""

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from collections import Counter
from io import BytesIO
from typing import Any
from urllib.parse import urlsplit

from pypdf import PdfReader

DEFAULT_HELPER_URL = "http://dsvgo-helper:23150"
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_PAGES = 200
MAX_PAGE_CHARACTERS = 100_000
MAX_TOTAL_CHARACTERS = 500_000
EXPECTED_SCOPE = (
    "manual_review_only; no_automatic_correction; no_redaction_guarantee; no_source_values_returned"
)
RESPONSE_KEYS = {
    "schema_version",
    "scope",
    "pages",
    "characters",
    "detected_counts",
    "detected",
    "review_counts",
    "review_candidates",
}
DETECTED_SPAN_KEYS = {"page", "type", "start", "end"}
REVIEW_SPAN_KEYS = {
    "page",
    "type",
    "start",
    "end",
    "reasons",
    "review_confidence",
}


class PrivacyReviewError(RuntimeError):
    """The local helper could not produce a trustworthy review result."""


class PrivacyReviewInputError(PrivacyReviewError):
    """The PDF text layer exceeds the bounded review contract."""


def extract_page_text(pdf_bytes: bytes) -> list[str]:
    """Extract bounded embedded text without running an OCR engine."""

    try:
        reader = PdfReader(BytesIO(pdf_bytes))
    except Exception as exc:  # noqa: BLE001 - all parser errors are input failures.
        raise PrivacyReviewInputError("PDF text layer could not be read") from exc
    if len(reader.pages) > MAX_PAGES:
        raise PrivacyReviewInputError("PDF exceeds the privacy-review page limit")

    pages: list[str] = []
    total_characters = 0
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception as exc:  # noqa: BLE001 - malformed text layers fail closed.
            raise PrivacyReviewInputError("PDF text layer could not be extracted") from exc
        if len(text) > MAX_PAGE_CHARACTERS:
            raise PrivacyReviewInputError("PDF page exceeds the privacy-review text limit")
        total_characters += len(text)
        if total_characters > MAX_TOTAL_CHARACTERS:
            raise PrivacyReviewInputError("PDF exceeds the privacy-review text limit")
        pages.append(text)
    return pages


def _validate_response(payload: Any, *, pages: list[str]) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise PrivacyReviewError("helper returned an unsupported response")
    if set(payload) != RESPONSE_KEYS or payload.get("scope") != EXPECTED_SCOPE:
        raise PrivacyReviewError("helper returned an unexpected response shape")
    if payload.get("pages") != len(pages):
        raise PrivacyReviewError("helper returned a mismatched page count")
    if payload.get("characters") != sum(map(len, pages)):
        raise PrivacyReviewError("helper returned a mismatched character count")

    declared_counts = {}
    for key in ("detected_counts", "review_counts"):
        counts = payload.get(key)
        if not isinstance(counts, dict) or any(
            not isinstance(name, str)
            or not isinstance(count, int)
            or isinstance(count, bool)
            or count < 0
            for name, count in counts.items()
        ):
            raise PrivacyReviewError("helper returned invalid counts")
        declared_counts[key] = counts

    actual_counts = {}
    for key in ("detected", "review_candidates"):
        spans = payload.get(key)
        if not isinstance(spans, list):
            raise PrivacyReviewError("helper returned invalid spans")
        counts: Counter[str] = Counter()
        for span in spans:
            if not isinstance(span, dict):
                raise PrivacyReviewError("helper returned an invalid span")
            expected_keys = REVIEW_SPAN_KEYS if key == "review_candidates" else DETECTED_SPAN_KEYS
            if set(span) != expected_keys:
                raise PrivacyReviewError("helper returned an unexpected span shape")
            page = span.get("page")
            start = span.get("start")
            end = span.get("end")
            if (
                not isinstance(page, int)
                or isinstance(page, bool)
                or not 1 <= page <= len(pages)
                or not isinstance(start, int)
                or isinstance(start, bool)
                or not isinstance(end, int)
                or isinstance(end, bool)
                or not 0 <= start < end <= len(pages[page - 1])
                or not isinstance(span.get("type"), str)
                or not span["type"]
            ):
                raise PrivacyReviewError("helper returned an invalid span")
            counts[span["type"]] += 1
            if key == "review_candidates":
                reasons = span.get("reasons")
                if (
                    not isinstance(reasons, list)
                    or not reasons
                    or any(
                        reason
                        not in {
                            "ocr_confusable_character",
                            "irregular_spacing",
                        }
                        for reason in reasons
                    )
                    or span.get("review_confidence") != "high"
                ):
                    raise PrivacyReviewError("helper returned invalid review reasons")
        actual_counts[key] = dict(sorted(counts.items()))

    if actual_counts["detected"] != declared_counts["detected_counts"]:
        raise PrivacyReviewError("helper returned inconsistent detection counts")
    if actual_counts["review_candidates"] != declared_counts["review_counts"]:
        raise PrivacyReviewError("helper returned inconsistent review counts")
    return payload


def request_review(
    pages: list[str],
    *,
    helper_url: str | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Send page text to the private helper and validate its span-only reply."""

    base_url = (helper_url or os.environ.get("DSVGO_HELPER_URL") or DEFAULT_HELPER_URL).rstrip("/")
    try:
        parsed_url = urlsplit(base_url)
        hostname = parsed_url.hostname
        helper_port = parsed_url.port
    except ValueError as exc:
        raise PrivacyReviewError("privacy-review helper URL is invalid") from exc
    if (
        parsed_url.scheme not in {"http", "https"}
        or not parsed_url.netloc
        or not hostname
        or parsed_url.username
        or parsed_url.password
        or parsed_url.query
        or parsed_url.fragment
        or helper_port == 0
        or "\\" in parsed_url.netloc
        or any(
            character.isspace() or ord(character) < 32 or ord(character) == 127
            for character in base_url
        )
    ):
        raise PrivacyReviewError("privacy-review helper URL is invalid")
    try:
        timeout_seconds = (
            timeout
            if timeout is not None
            else float(os.environ.get("DSVGO_HELPER_TIMEOUT", DEFAULT_TIMEOUT_SECONDS))
        )
    except (TypeError, ValueError) as exc:
        raise PrivacyReviewError("privacy-review helper timeout is invalid") from exc
    if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 30:
        raise PrivacyReviewError("privacy-review helper timeout is invalid")
    body = json.dumps({"pages": pages}, ensure_ascii=False).encode()
    request = urllib.request.Request(  # noqa: S310 - operator-controlled URL.
        f"{base_url}/v1/review",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
            if response.status != 200:
                raise PrivacyReviewError("helper returned an unsuccessful response")
            raw_response = response.read(1_000_001)
    except (OSError, urllib.error.HTTPError, urllib.error.URLError) as exc:
        raise PrivacyReviewError("privacy-review helper is unavailable") from exc
    if len(raw_response) > 1_000_000:
        raise PrivacyReviewError("helper response exceeds the size limit")
    try:
        payload = json.loads(raw_response)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PrivacyReviewError("helper returned invalid JSON") from exc
    return _validate_response(payload, pages=pages)


def review_pdf(pdf_bytes: bytes) -> dict[str, Any]:
    """Review only the PDF's existing text layer and return no source text."""

    pages = extract_page_text(pdf_bytes)
    result = request_review(pages)
    pages_with_text = sum(bool(page.strip()) for page in pages)
    result["extraction"] = {
        "method": "embedded_pdf_text_only",
        "pages": len(pages),
        "pages_with_text": pages_with_text,
        "pages_without_text": len(pages) - pages_with_text,
        "complete_for_image_only_pages": False,
    }
    return result
