"""SQLite storage layer: connection handling and schema migrations.

Schema versioning uses PRAGMA user_version. Each entry in MIGRATIONS moves
the schema one version forward; migrate() applies the missing tail. Never
edit an already-shipped migration - append a new one.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

# Each migration is a LIST of single statements so migrate() can run them
# one transaction per version (statement + user_version bump together). A
# failing statement rolls the whole step back rather than leaving the
# database half-migrated and unstartable. Never edit a shipped migration -
# append a new one.
MIGRATIONS: list[list[str]] = [
    # 001 - initial schema (docs/ARCHITECTURE.md, database schema)
    [
        """
        CREATE TABLE envelope (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft','out','done','declined','void')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        )
        """,
        """
        CREATE TABLE document (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            envelope_id INTEGER NOT NULL REFERENCES envelope(id) ON DELETE CASCADE,
            nc_file_id INTEGER,
            original_path TEXT NOT NULL,
            signed_path TEXT,
            page_count INTEGER,
            sha256_original TEXT,
            sha256_signed TEXT
        )
        """,
        "CREATE INDEX idx_document_envelope ON document(envelope_id)",
        """
        CREATE TABLE signer (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            envelope_id INTEGER NOT NULL REFERENCES envelope(id) ON DELETE CASCADE,
            order_index INTEGER NOT NULL DEFAULT 0,
            type TEXT NOT NULL CHECK (type IN ('nc_user','external')),
            nc_uid TEXT,
            email TEXT,
            display_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','notified','signed','declined')),
            token_hash TEXT,
            token_expires_at TEXT
        )
        """,
        "CREATE INDEX idx_signer_envelope ON signer(envelope_id)",
        """
        CREATE TABLE field (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
            signer_id INTEGER REFERENCES signer(id) ON DELETE SET NULL,
            page INTEGER NOT NULL,
            x REAL NOT NULL,
            y REAL NOT NULL,
            w REAL NOT NULL,
            h REAL NOT NULL,
            kind TEXT NOT NULL DEFAULT 'signature'
                CHECK (kind IN ('signature','initials','date','text','checkbox')),
            required INTEGER NOT NULL DEFAULT 1
        )
        """,
        "CREATE INDEX idx_field_document ON field(document_id)",
        """
        CREATE TABLE signature (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signer_id INTEGER NOT NULL REFERENCES signer(id) ON DELETE CASCADE,
            signed_at TEXT NOT NULL,
            ip TEXT,
            user_agent TEXT,
            appearance TEXT CHECK (appearance IN ('drawn','typed','image')),
            cert_fingerprint TEXT
        )
        """,
        """
        CREATE TABLE audit_event (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            envelope_id INTEGER NOT NULL REFERENCES envelope(id) ON DELETE CASCADE,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            meta_json TEXT
        )
        """,
        "CREATE INDEX idx_audit_envelope ON audit_event(envelope_id)",
    ],
    # 002 - per-page sizes in PDF points (JSON [[w,h], ...])
    ["ALTER TABLE document ADD COLUMN page_sizes TEXT"],
    # 003 - concurrency safety for the signing pass. Dedupe any signature
    # rows a pre-0.2.1 concurrency bug could have produced BEFORE building
    # the unique index, otherwise the index creation aborts and (in the old
    # non-transactional migrate) bricked the database.
    [
        "DELETE FROM signature WHERE id NOT IN (SELECT MIN(id) FROM signature GROUP BY signer_id)",
        "ALTER TABLE signer ADD COLUMN claimed_at TEXT",
        "CREATE UNIQUE INDEX idx_signature_signer ON signature(signer_id)",
    ],
    # 004 - claim ownership token so a stale-takeover cannot let an older
    # request release or finalize a newer request's claim.
    ["ALTER TABLE signer ADD COLUMN claim_token TEXT"],
    # 005 - separate read-only receipt credential for external signers.
    # The signing token remains revoked immediately after use; this token
    # can only read the post-signing receipt and, once complete, the final PDF.
    [
        "ALTER TABLE signer ADD COLUMN receipt_token_hash TEXT",
        "ALTER TABLE signer ADD COLUMN receipt_expires_at TEXT",
        """CREATE UNIQUE INDEX idx_signer_receipt_token
           ON signer(receipt_token_hash) WHERE receipt_token_hash IS NOT NULL""",
    ],
    # 006 - SMTP delivery state, per-link email verification and a separate
    # completion credential. The normal receipt token remains hash-only and
    # can stay open in the signer's browser while completion mail gets its
    # own independently revocable credential.
    [
        "ALTER TABLE signer ADD COLUMN email_verified_at TEXT",
        "ALTER TABLE signer ADD COLUMN verification_code_hash TEXT",
        "ALTER TABLE signer ADD COLUMN verification_code_expires_at TEXT",
        "ALTER TABLE signer ADD COLUMN verification_code_sent_at TEXT",
        "ALTER TABLE signer ADD COLUMN verification_attempts INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE signer ADD COLUMN invite_sent_at TEXT",
        "ALTER TABLE signer ADD COLUMN reminder_sent_at TEXT",
        "ALTER TABLE signer ADD COLUMN completion_sent_at TEXT",
        "ALTER TABLE signer ADD COLUMN last_mail_kind TEXT",
        "ALTER TABLE signer ADD COLUMN last_mail_status TEXT",
        "ALTER TABLE signer ADD COLUMN last_mail_at TEXT",
        "ALTER TABLE signer ADD COLUMN completion_token_hash TEXT",
        "ALTER TABLE signer ADD COLUMN completion_token_expires_at TEXT",
        """CREATE UNIQUE INDEX idx_signer_completion_token
           ON signer(completion_token_hash) WHERE completion_token_hash IS NOT NULL""",
    ],
    # 007 - owner-scoped retention policy plus a privacy-minimised deletion
    # ledger that intentionally survives envelope cascade deletion.
    [
        """ALTER TABLE envelope ADD COLUMN retention_hold INTEGER NOT NULL DEFAULT 0
           CHECK (retention_hold IN (0,1))""",
        """
        CREATE TABLE retention_policy (
            owner TEXT PRIMARY KEY,
            draft_days INTEGER NOT NULL DEFAULT 30
                CHECK (draft_days BETWEEN 1 AND 3650),
            terminal_days INTEGER NOT NULL DEFAULT 365
                CHECK (terminal_days BETWEEN 1 AND 3650),
            ledger_days INTEGER NOT NULL DEFAULT 365
                CHECK (ledger_days BETWEEN 1 AND 3650),
            auto_purge INTEGER NOT NULL DEFAULT 0 CHECK (auto_purge IN (0,1)),
            delete_files INTEGER NOT NULL DEFAULT 1 CHECK (delete_files IN (0,1)),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            last_run_at TEXT
        )
        """,
        """
        CREATE TABLE retention_event (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            envelope_id INTEGER NOT NULL,
            envelope_status TEXT NOT NULL,
            trigger TEXT NOT NULL CHECK (trigger IN ('manual','automatic')),
            result TEXT NOT NULL CHECK (result IN ('deleted','failed','skipped')),
            file_disposition TEXT NOT NULL CHECK (file_disposition IN ('trash_requested','kept')),
            file_count INTEGER NOT NULL DEFAULT 0,
            error_code TEXT,
            at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        )
        """,
        "CREATE INDEX idx_retention_event_owner ON retention_event(owner, id DESC)",
        "CREATE INDEX idx_envelope_retention ON envelope(created_by, status, updated_at)",
    ],
    # 008 - remember which files a purge deliberately left behind. Deleting
    # the envelope row also cascades away document.original_path/signed_path,
    # so with delete_files = 0 nothing would know where those PDFs live and a
    # later erasure request could not be honoured. Paths are only recorded
    # when the files still exist; a completed deletion stores nothing.
    [
        "ALTER TABLE retention_event ADD COLUMN kept_paths TEXT",
    ],
    # 009 - which handwriting face a typed signature was drawn with. Part of
    # the evidence: it is what the signer saw and approved, and it is what a
    # re-render of the same appearance would need. NULL for drawn/uploaded
    # signatures and for rows written before this version. No CHECK - the
    # valid set lives in filestead_sign.core.signature_render and is enforced at
    # the API boundary, and SQLite cannot alter a CHECK later.
    [
        "ALTER TABLE signature ADD COLUMN typed_style TEXT",
    ],
]


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a connection with sane defaults (WAL, foreign keys, row dicts)."""
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    # FastAPI may enter and exit a synchronous generator dependency on
    # different worker threads. One request still owns the connection
    # exclusively, but SQLite's default thread identity guard would reject
    # the final close in that legitimate hand-off.
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    # Requests run in a threadpool and a signing pass writes while others
    # read - wait for the lock instead of failing immediately.
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _run_migration_stmt(conn: sqlite3.Connection, stmt: str) -> None:
    try:
        conn.execute(stmt)
    except sqlite3.OperationalError as exc:
        # Tolerate re-running an ADD COLUMN on a database an older,
        # non-transactional migrate() left half-applied - the recovery path
        # for a database bricked by the pre-0.2.5 migration bug.
        if "duplicate column name" in str(exc).lower():
            return
        raise


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations transactionally; return the schema version.

    Each migration runs its statements AND its user_version bump inside one
    transaction (autocommit off for the duration), so a failing statement -
    e.g. a UNIQUE index that meets pre-existing duplicates - rolls the whole
    step back instead of leaving the database half-migrated and unstartable.
    """
    prev_isolation = conn.isolation_level
    conn.isolation_level = None  # manual BEGIN/COMMIT; DDL is transactional in SQLite
    try:
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        for version, statements in enumerate(MIGRATIONS, start=1):
            if version <= current:
                continue
            conn.execute("BEGIN")
            try:
                for stmt in statements:
                    _run_migration_stmt(conn, stmt)
                conn.execute(f"PRAGMA user_version = {version}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
    finally:
        conn.isolation_level = prev_isolation
    return len(MIGRATIONS)
