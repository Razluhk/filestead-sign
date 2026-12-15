import sqlite3
import threading

import pytest

from filestead_sign import db
from filestead_sign.db import envelopes as env_db

EXPECTED_TABLES = {
    "envelope",
    "document",
    "signer",
    "field",
    "signature",
    "audit_event",
    "retention_policy",
    "retention_event",
}


def fresh_conn() -> sqlite3.Connection:
    conn = db.connect(":memory:")
    db.migrate(conn)
    return conn


def test_migrate_from_zero_reaches_latest():
    conn = db.connect(":memory:")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    db.migrate(conn)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert version == len(db.MIGRATIONS) >= 1
    tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert EXPECTED_TABLES <= tables


def test_migrate_is_idempotent():
    conn = db.connect(":memory:")
    db.migrate(conn)
    before = conn.execute("PRAGMA user_version").fetchone()[0]
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == before


def test_request_connection_may_close_on_a_different_worker_thread():
    conn = db.connect(":memory:")
    errors: list[Exception] = []

    def close_connection() -> None:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - the assertion reports any close failure
            errors.append(exc)

    worker = threading.Thread(target=close_connection)
    worker.start()
    worker.join()
    assert errors == []


def test_envelope_roundtrip_with_audit():
    conn = fresh_conn()
    created = env_db.create_envelope(conn, "Test contract", "admin")
    assert created["id"] == 1
    assert created["title"] == "Test contract"
    assert created["status"] == "draft"
    assert created["created_by"] == "admin"
    assert created["created_at"]

    rows = env_db.list_envelopes(conn)
    assert [r["id"] for r in rows] == [1]

    audit = conn.execute("SELECT * FROM audit_event").fetchall()
    assert len(audit) == 1
    assert audit[0]["action"] == "envelope.created"
    assert audit[0]["actor"] == "admin"


def test_envelope_status_constraint_rejects_garbage():
    conn = fresh_conn()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO envelope (title, status, created_by) VALUES ('x', 'nonsense', 'a')"
        )


def test_cascade_delete_cleans_children():
    conn = fresh_conn()
    envelope = env_db.create_envelope(conn, "Doomed", "admin")
    conn.execute(
        "INSERT INTO document (envelope_id, original_path) VALUES (?, '/f.pdf')",
        (envelope["id"],),
    )
    conn.commit()
    conn.execute("DELETE FROM envelope WHERE id = ?", (envelope["id"],))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM document").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM audit_event").fetchone()[0] == 0
