import sqlite3

from filestead_sign import db
from filestead_sign.db import documents as doc_db
from filestead_sign.db import envelopes as env_db
from filestead_sign.db import fields as field_db
from filestead_sign.db import signers as signer_db


def fresh() -> tuple[sqlite3.Connection, int]:
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope = env_db.create_envelope(conn, "Phase 2", "admin")
    return conn, envelope["id"]


def make_document(conn: sqlite3.Connection, envelope_id: int) -> dict:
    return doc_db.create_document(
        conn,
        envelope_id,
        "FilesteadSign/envelope-1/contract.pdf",
        "ab" * 32,
        2,
        [[595.28, 841.89], [595.28, 841.89]],
        "admin",
    )


def test_document_roundtrip_with_page_sizes():
    conn, envelope_id = fresh()
    doc = make_document(conn, envelope_id)
    assert doc["page_count"] == 2
    assert doc["page_sizes"] == [[595.28, 841.89], [595.28, 841.89]]
    listed = doc_db.list_documents(conn, envelope_id)
    assert [d["id"] for d in listed] == [doc["id"]]
    actions = [r["action"] for r in conn.execute("SELECT action FROM audit_event")]
    assert "document.uploaded" in actions


def test_signer_add_list_delete():
    conn, envelope_id = fresh()
    signer = signer_db.add_signer(
        conn, envelope_id, "nc_user", "Anna Admin", "admin", nc_uid="anna"
    )
    assert signer["status"] == "pending"
    assert [s["id"] for s in signer_db.list_signers(conn, envelope_id)] == [signer["id"]]
    assert signer_db.delete_signer(conn, signer["id"], "admin") is True
    assert signer_db.list_signers(conn, envelope_id) == []
    assert signer_db.delete_signer(conn, 999, "admin") is False


def test_replace_fields_is_atomic_replace():
    conn, envelope_id = fresh()
    doc = make_document(conn, envelope_id)
    signer = signer_db.add_signer(
        conn, envelope_id, "nc_user", "Anna", "admin", nc_uid="anna"
    )
    first = field_db.replace_fields(
        conn,
        doc["id"],
        envelope_id,
        [
            {"page": 0, "x": 72, "y": 72, "w": 180, "h": 60, "kind": "signature",
             "signer_id": signer["id"], "required": True},
            {"page": 1, "x": 100, "y": 580, "w": 180, "h": 60, "kind": "date",
             "signer_id": None, "required": False},
        ],
        "admin",
    )
    assert len(first) == 2
    second = field_db.replace_fields(
        conn,
        doc["id"],
        envelope_id,
        [{"page": 1, "x": 10, "y": 20, "w": 30, "h": 40}],
        "admin",
    )
    assert len(second) == 1
    assert second[0]["kind"] == "signature"
    assert field_db.list_fields(conn, doc["id"]) == second


def test_deleting_signer_nulls_field_reference():
    conn, envelope_id = fresh()
    doc = make_document(conn, envelope_id)
    signer = signer_db.add_signer(
        conn, envelope_id, "external", "Gast", "admin", email="g@example.org"
    )
    field_db.replace_fields(
        conn,
        doc["id"],
        envelope_id,
        [{"page": 0, "x": 1, "y": 2, "w": 3, "h": 4, "signer_id": signer["id"]}],
        "admin",
    )
    signer_db.delete_signer(conn, signer["id"], "admin")
    fields = field_db.list_fields(conn, doc["id"])
    assert len(fields) == 1
    assert fields[0]["signer_id"] is None
