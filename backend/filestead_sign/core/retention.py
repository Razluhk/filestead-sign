"""Safe retention execution across SQLite metadata and Nextcloud files."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from typing import Any, Protocol

from filestead_sign import db
from filestead_sign.db import retention as retention_db

logger = logging.getLogger(__name__)


class FilesApi(Protocol):
    def delete(self, path: str) -> Any: ...


def _delete_path(files: FilesApi, path: str) -> None:
    try:
        files.delete(path)
    except FileNotFoundError:
        return
    except Exception as exc:
        if getattr(exc, "status_code", None) == 404:
            return
        raise


def _safe_rollback(conn: sqlite3.Connection) -> None:
    """Roll back if a transaction is open.

    The failure may be `BEGIN IMMEDIATE` itself losing the race for the write
    lock, in which case there is nothing to roll back and a blind ROLLBACK
    would raise out of the except block and abort the whole purge run.
    """
    if not conn.in_transaction:
        return
    try:
        conn.execute("ROLLBACK")
    except sqlite3.Error:
        logger.warning("retention rollback failed", exc_info=True)


def _paths_for_envelope(conn: sqlite3.Connection, envelope_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT original_path, signed_path FROM document WHERE envelope_id = ?",
        (envelope_id,),
    ).fetchall()
    return sorted(
        {
            path
            for row in rows
            for path in (row["original_path"], row["signed_path"])
            if path
        }
    )


def _deletion_targets(envelope_id: int, paths: list[str]) -> list[str]:
    """Collapse managed files to their envelope folder so old signed rounds go too."""
    folder = f"FilesteadSign/envelope-{envelope_id}"
    managed = [path for path in paths if path == folder or path.startswith(f"{folder}/")]
    outside = [path for path in paths if path not in managed]
    return ([folder] if managed else []) + outside


def purge_candidates(
    conn: sqlite3.Connection,
    *,
    owner: str,
    files: FilesApi,
    trigger: str,
    envelope_ids: set[int] | None = None,
) -> dict[str, Any]:
    """Delete currently eligible envelopes and record a minimal durable result.

    The write lock is acquired before eligibility is rechecked and is held
    through the file call. This prevents a draft from being sent while an
    automatic retention run is deleting it.
    """
    policy = retention_db.get_policy(conn, owner)
    candidates = retention_db.list_candidates(conn, owner, policy)
    if envelope_ids is not None:
        candidates = [row for row in candidates if row["id"] in envelope_ids]

    deleted: list[int] = []
    failed: list[int] = []
    automatic_disabled = False
    for candidate in candidates:
        envelope_id = candidate["id"]
        disposition = "trash_requested" if policy["delete_files"] else "kept"
        # Narrows as the pass progresses, so a failure records what actually
        # broke instead of always blaming the file backend.
        error_code = "db_unavailable"
        try:
            conn.execute("BEGIN IMMEDIATE")
            error_code = "db_error"
            # The preview can race with an owner changing the policy. Re-read
            # it under the write lock before touching files or metadata.
            current_policy = retention_db.get_policy(conn, owner)
            if trigger == "automatic" and not current_policy["auto_purge"]:
                conn.execute("COMMIT")
                automatic_disabled = True
                break
            disposition = (
                "trash_requested" if current_policy["delete_files"] else "kept"
            )
            eligible_ids = {
                row["id"]
                for row in retention_db.list_candidates(conn, owner, current_policy)
            }
            if envelope_id not in eligible_ids:
                retention_db.add_event(
                    conn,
                    owner=owner,
                    envelope_id=envelope_id,
                    envelope_status=candidate["status"],
                    trigger=trigger,
                    result="skipped",
                    file_disposition=disposition,
                    file_count=0,
                    error_code="no_longer_eligible",
                )
                conn.execute("COMMIT")
                continue

            paths = _paths_for_envelope(conn, envelope_id)
            targets = _deletion_targets(envelope_id, paths)
            if current_policy["delete_files"]:
                error_code = "file_delete_failed"
                for path in targets:
                    _delete_path(files, path)
                error_code = "db_error"
            conn.execute(
                "DELETE FROM envelope WHERE id = ? AND created_by = ?",
                (envelope_id, owner),
            )
            retention_db.add_event(
                conn,
                owner=owner,
                envelope_id=envelope_id,
                envelope_status=candidate["status"],
                trigger=trigger,
                result="deleted",
                file_disposition=disposition,
                file_count=len(paths),
                # Deleting the envelope cascades the document rows away, so
                # this ledger entry becomes the only remaining pointer to
                # files the owner asked us to leave in Nextcloud. Managed
                # files collapse to their envelope folder so every immutable
                # signing round remains reachable for a later erasure request.
                kept_paths=None if current_policy["delete_files"] else targets,
            )
            conn.execute("COMMIT")
            deleted.append(envelope_id)
        except Exception:  # noqa: BLE001 - file backends expose heterogeneous errors
            logger.warning("retention purge failed for envelope %s", envelope_id, exc_info=True)
            _safe_rollback(conn)
            failed.append(envelope_id)
            try:
                retention_db.add_event(
                    conn,
                    owner=owner,
                    envelope_id=envelope_id,
                    envelope_status=candidate["status"],
                    trigger=trigger,
                    result="failed",
                    file_disposition=disposition,
                    file_count=0,
                    error_code=error_code,
                )
                conn.commit()
            except sqlite3.Error:
                # Whatever broke the pass can equally block the ledger write
                # (a held write lock does both). Losing the audit line must
                # not also cost us the remaining candidates.
                _safe_rollback(conn)
                logger.warning(
                    "retention ledger write failed for envelope %s", envelope_id, exc_info=True
                )

    if not automatic_disabled or deleted or failed:
        retention_db.mark_run(conn, owner)
    return {
        "deleted_ids": deleted,
        "failed_ids": failed,
        "candidate_count": len(candidates),
    }


def run_automatic(
    db_path: str,
    files_for_owner: Callable[[str], FilesApi],
) -> dict[str, dict[str, Any]]:
    """Run every explicitly enabled owner policy once."""
    conn = db.connect(db_path)
    try:
        owners = [
            row["owner"]
            for row in conn.execute(
                "SELECT owner FROM retention_policy WHERE auto_purge = 1 ORDER BY owner"
            ).fetchall()
        ]
        results: dict[str, dict[str, Any]] = {}
        for owner in owners:
            try:
                results[owner] = purge_candidates(
                    conn,
                    owner=owner,
                    files=files_for_owner(owner),
                    trigger="automatic",
                )
            except Exception:  # noqa: BLE001 - one owner must not starve all others
                logger.warning(
                    "automatic retention run failed for owner %s",
                    owner,
                    exc_info=True,
                )
                results[owner] = {
                    "deleted_ids": [],
                    "failed_ids": [],
                    "candidate_count": 0,
                    "run_error": "owner_run_failed",
                }
        return results
    finally:
        conn.close()
