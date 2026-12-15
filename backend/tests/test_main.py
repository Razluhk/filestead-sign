from __future__ import annotations

import asyncio
import json

from filestead_sign.assets import bundle_paths
from filestead_sign.middleware import RequestBodyLimitMiddleware


def test_bundle_paths_follow_manifest_when_stale_assets_remain(tmp_path):
    (tmp_path / ".vite").mkdir()
    (tmp_path / "js").mkdir()
    (tmp_path / "css").mkdir()
    (tmp_path / ".vite" / "manifest.json").write_text(
        """{
          "index.html": {"file": "js/filestead-sign-current.mjs"},
          "style.css": {"file": "css/filestead-sign-current.css"}
        }""",
        encoding="utf-8",
    )
    for path in (
        "js/filestead-sign-current.js",
        "js/filestead-sign-stale.js",
        "css/filestead-sign-current.css",
        "css/filestead-sign-stale.css",
    ):
        (tmp_path / path).touch()
    assert bundle_paths(tmp_path) == (
        "js/filestead-sign-current",
        "css/filestead-sign-current",
    )


def _run_body_limit(
    messages,
    *,
    path="/api/v1/signers/1/sign",
    method="POST",
    headers=None,
    limit=8,
):
    called = False
    sent = []

    async def app(_scope, receive, send):
        nonlocal called
        called = True
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": body})

    queue = list(messages)

    async def receive():
        return queue.pop(0)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": headers or [],
    }
    asyncio.run(
        RequestBodyLimitMiddleware(
            app,
            max_bytes=limit,
            upload_max_bytes=limit,
            public_json_max_bytes=limit,
            json_max_bytes=limit,
        )(scope, receive, send)
    )
    return called, sent


def test_body_limit_rejects_chunked_request_without_content_length():
    called, sent = _run_body_limit(
        [
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"67890", "more_body": False},
        ]
    )

    assert called is False
    assert sent[0]["status"] == 413
    assert json.loads(sent[1]["body"])["detail"] == "request body too large"


def test_body_limit_rejects_large_content_length_before_app():
    called, sent = _run_body_limit(
        [],
        headers=[(b"content-length", b"9")],
    )

    assert called is False
    assert sent[0]["status"] == 413


def test_body_limit_rejects_negative_content_length_before_app():
    called, sent = _run_body_limit(
        [],
        headers=[(b"content-length", b"-1")],
    )

    assert called is False
    assert sent[0]["status"] == 413


def test_body_limit_replays_accepted_chunks():
    chunks = [
        {"type": "http.request", "body": b"123", "more_body": True},
        {"type": "http.request", "body": b"456", "more_body": False},
    ]
    called, sent = _run_body_limit(chunks)
    assert called is True
    assert sent[0]["status"] == 204
    assert sent[1]["body"] == b"123456"



def test_body_limit_caps_multipart_pdf_routes_before_parsing():
    for path in (
        "/api/v1/envelopes/1/documents",
        "/api/v1/validate",
    ):
        called, sent = _run_body_limit(
            [{"type": "http.request", "body": b"123456789", "more_body": False}],
            path=path,
            headers=[(b"content-type", b"multipart/form-data; boundary=x")],
        )
        assert called is False
        assert sent[0]["status"] == 413


def test_body_limit_covers_small_public_json_routes():
    called, sent = _run_body_limit(
        [{"type": "http.request", "body": b"123456789", "more_body": False}],
        path="/s/token/verification/confirm",
    )

    assert called is False
    assert sent[0]["status"] == 413


def test_body_limit_covers_internal_json_mutations_including_put():
    called, sent = _run_body_limit(
        [{"type": "http.request", "body": b"123456789", "more_body": False}],
        path="/api/v1/documents/1/fields",
        method="PUT",
        headers=[(b"content-type", b"application/json; charset=utf-8")],
    )

    assert called is False
    assert sent[0]["status"] == 413
