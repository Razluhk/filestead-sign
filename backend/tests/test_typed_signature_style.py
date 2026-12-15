"""The handwriting style travels from the request into the evidence row.

Which face a typed signature was written in is part of what the signer saw
and approved, so it has to survive the request rather than only exist while
the stamp is drawn.
"""
from __future__ import annotations

import sqlite3

from test_api_routes import as_user, make_ready_envelope

from filestead_sign.core import signature_render


def _signature_row(api) -> sqlite3.Row:
    conn = sqlite3.connect(api.db_path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM signature").fetchone()
    finally:
        conn.close()


def _sign(api, ready, **payload):
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")
    body = {"appearance": "typed", "typed_name": "Admin"}
    body.update(payload)
    return api.client.post(f"/api/v1/signers/{ready['signer']['id']}/sign", json=body)


def test_chosen_style_is_recorded(api):
    ready = make_ready_envelope(api)
    assert _sign(api, ready, typed_style="allura").status_code == 200
    assert _signature_row(api)["typed_style"] == "allura"


def test_omitted_style_records_the_default(api):
    ready = make_ready_envelope(api)
    assert _sign(api, ready).status_code == 200
    assert _signature_row(api)["typed_style"] == signature_render.DEFAULT_STYLE


def test_unknown_style_is_rejected(api):
    ready = make_ready_envelope(api)
    assert _sign(api, ready, typed_style="comic-sans").status_code == 422


def test_drawn_signature_records_no_style(api):
    ready = make_ready_envelope(api)
    api.client.post(f"/api/v1/envelopes/{ready['envelope']['id']}/send")
    from test_api_routes import DOT_PNG

    import base64

    response = api.client.post(
        f"/api/v1/signers/{ready['signer']['id']}/sign",
        json={
            "appearance": "drawn",
            "image_data": base64.b64encode(DOT_PNG).decode(),
            "typed_style": "allura",
        },
    )
    assert response.status_code == 200
    assert _signature_row(api)["typed_style"] is None


def test_style_appears_in_the_privacy_export(api):
    ready = make_ready_envelope(api)
    assert _sign(api, ready, typed_style="kalam").status_code == 200

    as_user(api, "admin")
    exported = api.client.get(f"/api/v1/envelopes/{ready['envelope']['id']}/export")
    assert exported.status_code == 200
    assert exported.json()["signatures"][0]["typed_style"] == "kalam"


def test_browser_timezone_is_accepted_and_not_recorded(api):
    """The zone renders the date and is then dropped: it is a weak location
    signal, like the client IP that is opt-in for the same reason."""
    ready = make_ready_envelope(api)
    assert _sign(api, ready, timezone="Pacific/Auckland").status_code == 200

    row = _signature_row(api)
    assert "Auckland" not in str(dict(row))

    as_user(api, "admin")
    exported = api.client.get(f"/api/v1/envelopes/{ready['envelope']['id']}/export")
    assert "Auckland" not in exported.text


def test_a_nonsense_timezone_is_rejected_by_shape(api):
    ready = make_ready_envelope(api)
    assert _sign(api, ready, timezone="../../etc/passwd").status_code == 422


def test_an_unknown_but_well_formed_timezone_still_signs(api):
    """Shape is validated, existence is not: a zone this server does not know
    must fall back, never block a signature."""
    ready = make_ready_envelope(api)
    assert _sign(api, ready, timezone="Mars/Olympus").status_code == 200
