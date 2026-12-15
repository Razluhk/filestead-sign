from __future__ import annotations

import sqlite3

from filestead_sign import db
from filestead_sign.core import retention as core_retention
from filestead_sign.db import envelopes as envelope_db
from filestead_sign.db import retention as retention_db


class Files:
    def __init__(self, paths: set[str], *, fail: bool = False):
        self.paths = paths
        self.fail = fail

    def delete(self, path: str) -> None:
        if self.fail:
            raise RuntimeError("storage unavailable")
        matches = {
            candidate
            for candidate in self.paths
            if candidate == path or candidate.startswith(f"{path}/")
        }
        if not matches:
            raise FileNotFoundError(path)
        self.paths.difference_update(matches)


class BlockedWrites:
    """A connection whose write transaction cannot start, as under a held lock."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def __getattr__(self, name: str):
        return getattr(self._conn, name)

    def execute(self, sql: str, *args, **kwargs):
        if sql.startswith("BEGIN IMMEDIATE"):
            raise sqlite3.OperationalError("database is locked")
        return self._conn.execute(sql, *args, **kwargs)


def old_envelope(
    conn: sqlite3.Connection,
    *,
    owner: str = "admin",
    status: str = "draft",
    title: str = "Old",
) -> tuple[int, str]:
    envelope = envelope_db.create_envelope(conn, title, owner)
    path = f"FilesteadSign/envelope-{envelope['id']}/old.pdf"
    conn.execute(
        "INSERT INTO document (envelope_id, original_path) VALUES (?, ?)",
        (envelope["id"], path),
    )
    conn.execute(
        """UPDATE envelope
           SET status = ?, updated_at = '2000-01-01T00:00:00.000Z'
           WHERE id = ?""",
        (status, envelope["id"]),
    )
    conn.commit()
    return envelope["id"], path


def test_policy_defaults_and_preview_scope():
    conn = db.connect(":memory:")
    db.migrate(conn)
    mine, _ = old_envelope(conn)
    old_envelope(conn, owner="other")
    old_envelope(conn, status="out")

    policy = retention_db.get_policy(conn, "admin")
    assert policy["draft_days"] == 30
    assert policy["terminal_days"] == 365
    assert policy["ledger_days"] == 365
    assert policy["auto_purge"] is False
    assert policy["delete_files"] is True
    assert [row["id"] for row in retention_db.list_candidates(conn, "admin")] == [mine]


def test_retention_hold_excludes_envelope_until_owner_releases_it():
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope_id, _ = old_envelope(conn)

    assert retention_db.set_hold(conn, envelope_id, "admin", enabled=True)
    conn.commit()
    assert retention_db.list_candidates(conn, "admin") == []

    assert retention_db.set_hold(conn, envelope_id, "admin", enabled=False)
    conn.commit()
    assert [row["id"] for row in retention_db.list_candidates(conn, "admin")] == [envelope_id]


def test_audited_draft_activity_refreshes_retention_clock():
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope_id, _ = old_envelope(conn)
    assert [row["id"] for row in retention_db.list_candidates(conn, "admin")] == [envelope_id]

    envelope_db.add_audit_event(conn, envelope_id, "admin", "document.fields_replaced")
    conn.commit()

    refreshed = envelope_db.get_envelope(conn, envelope_id)
    assert refreshed is not None
    assert refreshed["updated_at"] > "2000-01-01T00:00:00.000Z"
    assert retention_db.list_candidates(conn, "admin") == []


def test_purge_deletes_files_and_metadata_but_keeps_minimal_ledger():
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope_id, path = old_envelope(conn, status="done", title="Private contract title")
    previous_round = path.replace(".pdf", ".signed.1.pdf")
    files = Files({path, previous_round})

    result = core_retention.purge_candidates(
        conn,
        owner="admin",
        files=files,
        trigger="manual",
        envelope_ids={envelope_id},
    )

    assert result["deleted_ids"] == [envelope_id]
    assert files.paths == set()
    assert envelope_db.get_envelope(conn, envelope_id) is None
    event = retention_db.list_events(conn, "admin")[0]
    assert event["envelope_id"] == envelope_id
    assert event["result"] == "deleted"
    assert event["file_disposition"] == "trash_requested"
    assert "title" not in event
    assert "path" not in event


def test_failed_file_delete_retains_metadata_for_retry():
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope_id, path = old_envelope(conn, status="void")
    retention_db.set_policy(
        conn,
        "admin",
        draft_days=30,
        terminal_days=365,
        ledger_days=365,
        auto_purge=True,
        delete_files=True,
    )

    result = core_retention.purge_candidates(
        conn,
        owner="admin",
        files=Files({path}, fail=True),
        trigger="automatic",
    )

    assert result["failed_ids"] == [envelope_id]
    assert envelope_db.get_envelope(conn, envelope_id) is not None
    event = retention_db.list_events(conn, "admin")[0]
    assert event["result"] == "failed"
    assert event["error_code"] == "file_delete_failed"


def test_purge_rechecks_changed_policy_before_deleting(monkeypatch):
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope_id, path = old_envelope(conn)
    conn.execute(
        "UPDATE envelope SET updated_at = '2025-01-01T00:00:00.000Z' WHERE id = ?",
        (envelope_id,),
    )
    conn.commit()
    files = Files({path})
    original_list_candidates = retention_db.list_candidates
    calls = 0

    def change_policy_after_preview(conn, owner, policy=None):
        nonlocal calls
        rows = original_list_candidates(conn, owner, policy)
        calls += 1
        if calls == 1:
            retention_db.set_policy(
                conn,
                owner,
                draft_days=3650,
                terminal_days=3650,
                ledger_days=365,
                auto_purge=False,
                delete_files=False,
            )
        return rows

    monkeypatch.setattr(retention_db, "list_candidates", change_policy_after_preview)

    result = core_retention.purge_candidates(
        conn,
        owner="admin",
        files=files,
        trigger="manual",
        envelope_ids={envelope_id},
    )

    assert result["deleted_ids"] == []
    assert result["failed_ids"] == []
    assert files.paths == {path}
    assert envelope_db.get_envelope(conn, envelope_id) is not None
    event = retention_db.list_events(conn, "admin")[0]
    assert event["result"] == "skipped"
    assert event["error_code"] == "no_longer_eligible"


def test_automatic_purge_stops_when_policy_is_disabled_after_preview(monkeypatch):
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope_id, path = old_envelope(conn)
    retention_db.set_policy(
        conn,
        "admin",
        draft_days=1,
        terminal_days=1,
        ledger_days=365,
        auto_purge=True,
        delete_files=True,
    )
    original_list_candidates = retention_db.list_candidates
    calls = 0

    def disable_after_preview(conn, owner, policy=None):
        nonlocal calls
        rows = original_list_candidates(conn, owner, policy)
        calls += 1
        if calls == 1:
            retention_db.set_policy(
                conn,
                owner,
                draft_days=1,
                terminal_days=1,
                ledger_days=365,
                auto_purge=False,
                delete_files=True,
            )
        return rows

    monkeypatch.setattr(retention_db, "list_candidates", disable_after_preview)

    result = core_retention.purge_candidates(
        conn,
        owner="admin",
        files=Files({path}),
        trigger="automatic",
    )

    assert result["deleted_ids"] == []
    assert result["failed_ids"] == []
    assert envelope_db.get_envelope(conn, envelope_id) is not None
    assert retention_db.list_events(conn, "admin") == []


def test_purge_without_file_deletion_records_where_the_files_stayed():
    """The retained folder keeps every immutable round reachable after cascade."""
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope_id, path = old_envelope(conn, status="done")
    folder = f"FilesteadSign/envelope-{envelope_id}"
    previous_round = f"{folder}/old.signed.1.previous.pdf"
    latest_round = f"{folder}/old.signed.2.current.pdf"
    conn.execute(
        "UPDATE document SET signed_path = ? WHERE envelope_id = ?",
        (latest_round, envelope_id),
    )
    conn.commit()
    retention_db.set_policy(
        conn,
        "admin",
        draft_days=30,
        terminal_days=365,
        ledger_days=365,
        auto_purge=False,
        delete_files=False,
    )
    files = Files({path, previous_round, latest_round})

    result = core_retention.purge_candidates(
        conn,
        owner="admin",
        files=files,
        trigger="manual",
        envelope_ids={envelope_id},
    )

    assert result["deleted_ids"] == [envelope_id]
    assert files.paths == {path, previous_round, latest_round}
    assert envelope_db.get_envelope(conn, envelope_id) is None
    event = retention_db.list_events(conn, "admin")[0]
    assert event["file_disposition"] == "kept"
    assert event["kept_paths"] == [folder]
    assert any(
        previous_round == kept or previous_round.startswith(f"{kept}/")
        for kept in event["kept_paths"]
    )


def test_purge_that_deletes_files_keeps_no_path_in_the_ledger():
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope_id, path = old_envelope(conn, status="done")

    core_retention.purge_candidates(
        conn,
        owner="admin",
        files=Files({path}),
        trigger="manual",
        envelope_ids={envelope_id},
    )

    assert retention_db.list_events(conn, "admin")[0]["kept_paths"] == []


def test_purge_without_file_deletion_keeps_legacy_location_explicit():
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope_id, _path = old_envelope(conn, status="done")
    legacy_path = "Legacy-FilesteadSign/old.pdf"
    conn.execute(
        "UPDATE document SET original_path = ? WHERE envelope_id = ?",
        (legacy_path, envelope_id),
    )
    retention_db.set_policy(
        conn,
        "admin",
        draft_days=30,
        terminal_days=365,
        ledger_days=365,
        auto_purge=False,
        delete_files=False,
    )
    conn.commit()

    core_retention.purge_candidates(
        conn,
        owner="admin",
        files=Files({legacy_path}),
        trigger="manual",
        envelope_ids={envelope_id},
    )

    event = retention_db.list_events(conn, "admin")[0]
    assert event["kept_paths"] == [legacy_path]


def test_purge_survives_a_database_failure_and_names_it_correctly():
    """A blind ROLLBACK used to raise out of the except block and kill the run."""
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope_id, path = old_envelope(conn, status="done")

    result = core_retention.purge_candidates(
        BlockedWrites(conn),
        owner="admin",
        files=Files({path}),
        trigger="automatic",
        envelope_ids={envelope_id},
    )

    assert result["failed_ids"] == [envelope_id]
    assert envelope_db.get_envelope(conn, envelope_id) is not None
    event = retention_db.list_events(conn, "admin")[0]
    assert event["result"] == "failed"
    assert event["error_code"] == "db_unavailable"


def test_automatic_run_only_executes_enabled_policies(tmp_path):
    db_path = tmp_path / "retention.db"
    conn = db.connect(db_path)
    db.migrate(conn)
    enabled_id, enabled_path = old_envelope(conn, owner="enabled")
    disabled_id, disabled_path = old_envelope(conn, owner="disabled")
    retention_db.set_policy(
        conn,
        "enabled",
        draft_days=1,
        terminal_days=1,
        ledger_days=30,
        auto_purge=True,
        delete_files=True,
    )
    retention_db.set_policy(
        conn,
        "disabled",
        draft_days=1,
        terminal_days=1,
        ledger_days=30,
        auto_purge=False,
        delete_files=True,
    )
    conn.close()
    stores = {
        "enabled": Files({enabled_path}),
        "disabled": Files({disabled_path}),
    }

    result = core_retention.run_automatic(str(db_path), stores.__getitem__)

    assert result["enabled"]["deleted_ids"] == [enabled_id]
    check = db.connect(db_path)
    assert envelope_db.get_envelope(check, enabled_id) is None
    assert envelope_db.get_envelope(check, disabled_id) is not None
    check.close()


def test_automatic_run_continues_after_one_owner_storage_setup_fails(tmp_path):
    db_path = tmp_path / "retention-isolation.db"
    conn = db.connect(db_path)
    db.migrate(conn)
    broken_id, _broken_path = old_envelope(conn, owner="broken")
    healthy_id, healthy_path = old_envelope(conn, owner="healthy")
    for owner in ("broken", "healthy"):
        retention_db.set_policy(
            conn,
            owner,
            draft_days=1,
            terminal_days=1,
            ledger_days=30,
            auto_purge=True,
            delete_files=True,
        )
    conn.close()

    def files_for_owner(owner):
        if owner == "broken":
            raise RuntimeError("storage unavailable")
        return Files({healthy_path})

    result = core_retention.run_automatic(str(db_path), files_for_owner)

    assert result["broken"]["run_error"] == "owner_run_failed"
    assert result["healthy"]["deleted_ids"] == [healthy_id]
    check = db.connect(db_path)
    assert envelope_db.get_envelope(check, broken_id) is not None
    assert envelope_db.get_envelope(check, healthy_id) is None
    check.close()


def test_retention_api_preview_policy_and_confirmed_purge(api):
    envelope = api.client.post("/api/v1/envelopes", json={"title": "Old draft"}).json()

    conn = sqlite3.connect(api.db_path)
    conn.execute(
        """UPDATE envelope SET updated_at = '2000-01-01T00:00:00.000Z'
           WHERE id = ?""",
        (envelope["id"],),
    )
    conn.commit()
    conn.close()

    overview = api.client.get("/api/v1/retention")
    assert overview.status_code == 200
    assert [row["id"] for row in overview.json()["candidates"]] == [envelope["id"]]
    assert "Papierkorb" in overview.json()["nextcloud_notice"]

    hold = api.client.put(
        f"/api/v1/envelopes/{envelope['id']}/retention-hold",
        json={"enabled": True},
    )
    assert hold.status_code == 200
    assert api.client.get("/api/v1/retention").json()["candidates"] == []
    api.state["user"] = "mallory"
    assert (
        api.client.put(
            f"/api/v1/envelopes/{envelope['id']}/retention-hold",
            json={"enabled": False},
        ).status_code
        == 403
    )
    api.state["user"] = "admin"
    api.client.put(
        f"/api/v1/envelopes/{envelope['id']}/retention-hold",
        json={"enabled": False},
    )
    # Recreate an eligible old draft after the hold change itself refreshed
    # the activity clock.
    conn = sqlite3.connect(api.db_path)
    conn.execute(
        "UPDATE envelope SET updated_at = '2000-01-01T00:00:00.000Z' WHERE id = ?",
        (envelope["id"],),
    )
    conn.commit()
    conn.close()

    invalid = api.client.post(
        "/api/v1/retention/purge",
        json={"envelope_ids": [envelope["id"]], "confirmation": "NO"},
    )
    assert invalid.status_code == 422

    policy = api.client.put(
        "/api/v1/retention/policy",
        json={
            "draft_days": 10,
            "terminal_days": 400,
            "ledger_days": 90,
            "auto_purge": False,
            "delete_files": False,
        },
    )
    assert policy.status_code == 200
    assert policy.json()["policy"]["delete_files"] is False
    assert policy.json()["policy"]["ledger_days"] == 90

    purge = api.client.post(
        "/api/v1/retention/purge",
        json={
            "envelope_ids": [envelope["id"]],
            "confirmation": "DELETE_ELIGIBLE",
        },
    )
    assert purge.status_code == 200
    assert purge.json()["deleted_ids"] == [envelope["id"]]
    assert api.client.get(f"/api/v1/envelopes/{envelope['id']}").status_code == 404


def test_mark_run_prunes_expired_ledger_entries():
    conn = db.connect(":memory:")
    db.migrate(conn)
    retention_db.set_policy(
        conn,
        "admin",
        draft_days=30,
        terminal_days=365,
        ledger_days=30,
        auto_purge=False,
        delete_files=True,
    )
    retention_db.add_event(
        conn,
        owner="admin",
        envelope_id=1,
        envelope_status="draft",
        trigger="manual",
        result="deleted",
        file_disposition="trash_requested",
        file_count=1,
    )
    retention_db.add_event(
        conn,
        owner="admin",
        envelope_id=8,
        envelope_status="done",
        trigger="manual",
        result="deleted",
        file_disposition="kept",
        file_count=1,
    )
    conn.execute(
        "UPDATE retention_event SET at = '2000-01-01T00:00:00.000Z' WHERE owner = ?",
        ("admin",),
    )
    conn.commit()

    retention_db.mark_run(conn, "admin")

    assert retention_db.list_events(conn, "admin") == []


def test_mark_run_preserves_expired_retained_file_locations():
    conn = db.connect(":memory:")
    db.migrate(conn)
    retention_db.set_policy(
        conn,
        "admin",
        draft_days=30,
        terminal_days=365,
        ledger_days=30,
        auto_purge=False,
        delete_files=False,
    )
    retention_db.add_event(
        conn,
        owner="admin",
        envelope_id=7,
        envelope_status="done",
        trigger="manual",
        result="deleted",
        file_disposition="kept",
        file_count=2,
        kept_paths=["FilesteadSign/envelope-7"],
    )
    conn.execute(
        "UPDATE retention_event SET at = '2000-01-01T00:00:00.000Z' WHERE owner = ?",
        ("admin",),
    )
    conn.commit()

    retention_db.mark_run(conn, "admin")

    events = retention_db.list_events(conn, "admin")
    assert len(events) == 1
    assert events[0]["kept_paths"] == ["FilesteadSign/envelope-7"]
