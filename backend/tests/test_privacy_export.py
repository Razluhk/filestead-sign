import json
import sqlite3
from typing import Any

from filestead_sign import db
from filestead_sign.db import documents as doc_db
from filestead_sign.db import envelopes as env_db
from filestead_sign.db import fields as field_db
from filestead_sign.db import signers as signer_db
from filestead_sign.db.privacy import build_envelope_export


FORBIDDEN_KEYS = {
    "token_hash",
    "token_expires_at",
    "claimed_at",
    "claim_token",
}


def _fresh() -> tuple[sqlite3.Connection, int]:
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope = env_db.create_envelope(conn, "Export contract", "owner")
    return conn, envelope["id"]


def _all_keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {nested for item in value.values() for nested in _all_keys(item)}
    if isinstance(value, list):
        return {nested for item in value for nested in _all_keys(item)}
    return set()


def _complete_envelope(conn: sqlite3.Connection, envelope_id: int) -> dict[str, Any]:
    document = doc_db.create_document(
        conn,
        envelope_id,
        f"FilesteadSign/envelope-{envelope_id}/contract.pdf",
        "original-hash",
        2,
        [[595.0, 842.0], [612.0, 792.0]],
        "owner",
        nc_file_id=4711,
    )
    later = signer_db.add_signer(
        conn,
        envelope_id,
        "external",
        "External Signer",
        "owner",
        order_index=2,
        email="external@example.test",
    )
    first = signer_db.add_signer(
        conn,
        envelope_id,
        "nc_user",
        "Internal Signer",
        "owner",
        order_index=1,
        nc_uid="internal",
    )
    field_db.replace_fields(
        conn,
        document["id"],
        envelope_id,
        [
            {
                "page": 1,
                "x": 10,
                "y": 20,
                "w": 30,
                "h": 40,
                "kind": "date",
                "signer_id": later["id"],
                "required": False,
            },
            {
                "page": 0,
                "x": 50,
                "y": 60,
                "w": 70,
                "h": 80,
                "kind": "signature",
                "signer_id": first["id"],
                "required": True,
            },
        ],
        "owner",
    )
    conn.execute(
        """UPDATE signer
           SET token_hash = 'secret-token-hash',
               token_expires_at = '2099-01-01T00:00:00Z',
               claimed_at = '2098-01-01T00:00:00Z',
               claim_token = 'secret-claim-token'
           WHERE id = ?""",
        (later["id"],),
    )
    conn.execute(
        """INSERT INTO signature
           (signer_id, signed_at, ip, user_agent, appearance, cert_fingerprint)
           VALUES (?, '2026-07-29T10:02:00Z', '192.0.2.2', 'Agent B',
                   'typed', 'fingerprint-b')""",
        (later["id"],),
    )
    conn.execute(
        """INSERT INTO signature
           (signer_id, signed_at, ip, user_agent, appearance, cert_fingerprint)
           VALUES (?, '2026-07-29T10:01:00Z', '192.0.2.1', 'Agent A',
                   'drawn', 'fingerprint-a')""",
        (first["id"],),
    )
    env_db.add_audit_event(
        conn,
        envelope_id,
        "owner",
        "privacy.probe",
        {
            "safe": "kept",
            "nested": {
                "token_hash": "must-not-leak",
                "items": [{"claim_token": "must-not-leak"}, {"safe": True}],
            },
        },
    )
    conn.execute(
        """UPDATE audit_event
           SET at = printf('2026-07-29T10:00:%02dZ', id)
           WHERE envelope_id = ?""",
        (envelope_id,),
    )
    conn.commit()
    return {"document": document, "first": first, "later": later}


def test_build_envelope_export_is_complete_and_whitelisted():
    conn, envelope_id = _fresh()
    created = _complete_envelope(conn, envelope_id)

    manifest = build_envelope_export(conn, envelope_id)

    assert manifest is not None
    assert set(manifest) == {"envelope", "documents", "signers", "signatures", "audit"}
    assert manifest["envelope"] == {
        key: manifest["envelope"][key]
        for key in ("id", "title", "status", "created_by", "created_at", "updated_at")
    }
    assert manifest["documents"][0] == {
        "id": created["document"]["id"],
        "envelope_id": envelope_id,
        "nc_file_id": 4711,
        "original_path": f"FilesteadSign/envelope-{envelope_id}/contract.pdf",
        "signed_path": None,
        "page_count": 2,
        "sha256_original": "original-hash",
        "sha256_signed": None,
        "page_sizes": [[595.0, 842.0], [612.0, 792.0]],
        "fields": manifest["documents"][0]["fields"],
    }
    assert [field["page"] for field in manifest["documents"][0]["fields"]] == [0, 1]
    assert [signer["id"] for signer in manifest["signers"]] == [
        created["first"]["id"],
        created["later"]["id"],
    ]
    assert manifest["signers"][1]["email"] == "external@example.test"
    assert manifest["signers"][0]["nc_uid"] == "internal"
    assert [signature["signed_at"] for signature in manifest["signatures"]] == [
        "2026-07-29T10:01:00Z",
        "2026-07-29T10:02:00Z",
    ]
    probe = next(event for event in manifest["audit"] if event["action"] == "privacy.probe")
    assert probe["meta"] == {"safe": "kept", "nested": {"items": [{}, {"safe": True}]}}


def test_export_is_sorted_json_serializable_and_has_no_secret_keys():
    conn, envelope_id = _fresh()
    _complete_envelope(conn, envelope_id)

    manifest = build_envelope_export(conn, envelope_id)

    assert manifest is not None
    assert [event["at"] for event in manifest["audit"]] == sorted(
        event["at"] for event in manifest["audit"]
    )
    assert json.loads(json.dumps(manifest, sort_keys=True)) == manifest
    assert _all_keys(manifest).isdisjoint(FORBIDDEN_KEYS)
    serialized = json.dumps(manifest)
    assert "secret-token-hash" not in serialized
    assert "secret-claim-token" not in serialized
    assert "must-not-leak" not in serialized


def test_missing_envelope_returns_none():
    conn, _envelope_id = _fresh()

    assert build_envelope_export(conn, 999_999) is None


def test_malformed_legacy_audit_metadata_is_not_returned_raw():
    conn, envelope_id = _fresh()
    conn.execute(
        """INSERT INTO audit_event (envelope_id, actor, action, meta_json)
           VALUES (?, 'legacy', 'legacy.event', ?)""",
        (envelope_id, '{"token_hash":"secret"'),
    )
    conn.commit()

    manifest = build_envelope_export(conn, envelope_id)

    assert manifest is not None
    event = next(item for item in manifest["audit"] if item["action"] == "legacy.event")
    assert event["meta"] == {"unparsed": True}
    assert "secret" not in json.dumps(manifest)
