"""Regression tests for the review findings of 2026-07-22 (P1/P2).

Each test pins one concrete failure mode that the code allowed before.
"""

import datetime
import os
import sqlite3
import stat
import threading
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ObjectIdentifier
from fastapi import HTTPException
from fpdf import FPDF

from filestead_sign import db
from filestead_sign.api import execute_decline, verify_document_state
from filestead_sign.core import ca
from filestead_sign.core.signing import FieldBox, sign_for_signer, validate_document
from filestead_sign.db import documents as doc_db
from filestead_sign.db import envelopes as env_db
from filestead_sign.db import signers as signer_db


def envelope_with_two_signers() -> tuple[sqlite3.Connection, dict, dict, dict]:
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope = env_db.create_envelope(conn, "Guards", "admin")
    first = signer_db.add_signer(
        conn, envelope["id"], "nc_user", "Erste", "admin", order_index=0, nc_uid="admin"
    )
    second = signer_db.add_signer(
        conn,
        envelope["id"],
        "external",
        "Zweite",
        "admin",
        order_index=1,
        email="e@example.org",
    )
    env_db.set_status(conn, envelope["id"], "out")
    conn.commit()
    envelope = env_db.get_envelope(conn, envelope["id"])
    return conn, envelope, first, second


# --- finding 1: the document may be swapped in the owner's files ------------


def test_hash_mismatch_on_original_is_rejected():
    document = {
        "original_path": "a.pdf",
        "signed_path": None,
        "sha256_original": "ab" * 32,
        "sha256_signed": None,
    }
    with pytest.raises(HTTPException) as exc:
        verify_document_state(document, b"tampered bytes")
    assert exc.value.status_code == 409


def test_missing_document_hash_is_rejected_instead_of_failing_open():
    document = {
        "original_path": "a.pdf",
        "signed_path": None,
        "sha256_original": None,
        "sha256_signed": None,
    }

    with pytest.raises(HTTPException) as exc:
        verify_document_state(document, b"%PDF-1.7")

    assert exc.value.status_code == 409


def test_hash_mismatch_on_signed_version_is_rejected():
    """The dangerous case: signer 2 must not sign a swapped signed.pdf and
    thereby inherit signer 1's recorded signature."""
    import hashlib

    good = b"%PDF-1.7 signed by signer 1"
    document = {
        "original_path": "a.pdf",
        "signed_path": "a.signed.pdf",
        "sha256_original": "cd" * 32,
        "sha256_signed": hashlib.sha256(good).hexdigest(),
    }
    assert verify_document_state(document, good)  # unchanged file passes
    with pytest.raises(HTTPException) as exc:
        verify_document_state(document, b"%PDF-1.7 someone else's file")
    assert exc.value.status_code == 409


# --- finding 2: two parallel requests for the same signing task -------------


def test_claim_is_exclusive():
    conn, _envelope, first, _second = envelope_with_two_signers()
    assert signer_db.claim_for_signing(conn, first["id"]) is not None
    assert signer_db.claim_for_signing(conn, first["id"]) is None


def test_claim_can_be_released_and_retaken():
    conn, _envelope, first, _second = envelope_with_two_signers()
    token = signer_db.claim_for_signing(conn, first["id"])
    assert token is not None
    signer_db.release_claim(conn, first["id"], token)
    assert signer_db.claim_for_signing(conn, first["id"]) is not None


def test_release_only_by_owning_token():
    """A stale-taken-over older request must not release the new holder's claim."""
    conn, _envelope, first, _second = envelope_with_two_signers()
    token_old = signer_db.claim_for_signing(conn, first["id"])
    conn.execute(
        "UPDATE signer SET claimed_at = '2020-01-01T00:00:00Z' WHERE id = ?", (first["id"],)
    )
    conn.commit()
    token_new = signer_db.claim_for_signing(conn, first["id"])  # takeover
    assert token_new is not None and token_new != token_old
    signer_db.release_claim(conn, first["id"], token_old)  # old request's late release
    # the new holder's claim must still be intact
    assert signer_db.get_signer(conn, first["id"])["claim_token"] == token_new


def test_claim_refused_once_signed():
    conn, _envelope, first, _second = envelope_with_two_signers()
    signer_db.set_status(conn, first["id"], "signed")
    conn.commit()
    assert signer_db.claim_for_signing(conn, first["id"]) is None


def test_stale_claim_can_be_taken_over():
    conn, _envelope, first, _second = envelope_with_two_signers()
    assert signer_db.claim_for_signing(conn, first["id"]) is not None
    conn.execute(
        "UPDATE signer SET claimed_at = '2020-01-01T00:00:00Z' WHERE id = ?",
        (first["id"],),
    )
    conn.commit()
    assert signer_db.claim_for_signing(conn, first["id"]) is not None


def test_only_one_signature_row_per_signer():
    conn, _envelope, first, _second = envelope_with_two_signers()
    conn.execute(
        "INSERT INTO signature (signer_id, signed_at, appearance) VALUES (?, 'now', 'typed')",
        (first["id"],),
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO signature (signer_id, signed_at, appearance) VALUES (?, 'now', 'typed')",
            (first["id"],),
        )


# --- finding 3: declining out of turn ---------------------------------------


def test_later_signer_cannot_decline_before_their_turn():
    conn, envelope, _first, second = envelope_with_two_signers()
    with pytest.raises(HTTPException) as exc:
        execute_decline(conn, envelope, second, "external:e@example.org", "nope")
    assert exc.value.status_code == 409
    assert env_db.get_envelope(conn, envelope["id"])["status"] == "out"


def test_current_signer_can_decline():
    conn, envelope, first, _second = envelope_with_two_signers()
    execute_decline(conn, envelope, first, "admin", "kein Interesse")
    assert env_db.get_envelope(conn, envelope["id"])["status"] == "declined"
    assert signer_db.get_signer(conn, first["id"])["status"] == "declined"


def test_later_signer_can_decline_once_it_is_their_turn():
    conn, envelope, first, second = envelope_with_two_signers()
    signer_db.set_status(conn, first["id"], "signed")
    conn.commit()
    execute_decline(conn, envelope, second, "external:e@example.org", None)
    assert env_db.get_envelope(conn, envelope["id"])["status"] == "declined"


# --- finding 4: concurrent first-time CA generation -------------------------


def test_concurrent_ca_generation_yields_one_consistent_set(tmp_path):
    ca_dir = tmp_path / "ca"
    results = []
    barrier = threading.Barrier(4)

    def worker():
        barrier.wait()
        results.append(ca.ensure_signing_material(ca_dir))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == 4
    assert len({p for p, _ in results}) == 1
    assert len({pw for _, pw in results}) == 1, "threads saw different passphrases"
    # The published material must be loadable as a whole (cert matches key).
    from pyhanko.sign import signers as pyhanko_signers

    p12, passphrase = results[0]
    assert pyhanko_signers.SimpleSigner.load_pkcs12(str(p12), passphrase=passphrase)
    assert not list(tmp_path.glob(".ca-tmp-*")), "temp directory left behind"


def test_caller_waits_while_first_generation_is_being_published(tmp_path, monkeypatch):
    ca_dir = tmp_path / "ca"
    ca_published = threading.Event()
    continue_publication = threading.Event()
    second_finished = threading.Event()
    results = []
    errors = []
    real_replace = ca.os.replace

    def paused_replace(source, destination):
        real_replace(source, destination)
        if os.fspath(destination).endswith("ca.pem"):
            ca_published.set()
            continue_publication.wait(timeout=5)

    def worker(done=None):
        try:
            results.append(ca.ensure_signing_material(ca_dir))
        except Exception as exc:  # noqa: BLE001 - assertions inspect cross-thread errors
            errors.append(exc)
        finally:
            if done:
                done.set()

    monkeypatch.setattr(ca.os, "replace", paused_replace)
    first = threading.Thread(target=worker)
    second = threading.Thread(target=worker, args=(second_finished,))
    first.start()
    try:
        assert ca_published.wait(timeout=5)
        second.start()
        assert not second_finished.wait(timeout=0.2)
    finally:
        continue_publication.set()
    first.join(timeout=5)
    second.join(timeout=5)

    assert not first.is_alive() and not second.is_alive()
    assert errors == []
    assert len(results) == 2
    assert results[0] == results[1]


def test_incomplete_ca_material_fails_closed_without_replacing_trust_root(tmp_path):
    ca_dir = tmp_path / "ca"
    ca.ensure_signing_material(ca_dir)
    original_p12 = (ca_dir / "signer.p12").read_bytes()
    (ca_dir / "ca.pem").unlink()

    with pytest.raises(RuntimeError, match="incomplete Filestead Sign CA material"):
        ca.ensure_signing_material(ca_dir)

    assert (ca_dir / "signer.p12").read_bytes() == original_p12
    assert not (ca_dir / "ca.pem").exists()


@pytest.mark.parametrize(
    "damaged_name", ["ca.pem", "ca_key.pem", "signer.p12", "passphrase"]
)
def test_damaged_ca_material_fails_closed_without_regeneration(tmp_path, damaged_name):
    ca_dir = tmp_path / "ca"
    ca.ensure_signing_material(ca_dir)
    original = {name: (ca_dir / name).read_bytes() for name in ca._MATERIAL_NAMES}
    (ca_dir / damaged_name).write_bytes(b"damaged")

    with pytest.raises(RuntimeError, match="invalid Filestead Sign CA material"):
        ca.ensure_signing_material(ca_dir)

    for name in ca._MATERIAL_NAMES:
        expected = b"damaged" if name == damaged_name else original[name]
        assert (ca_dir / name).read_bytes() == expected


def test_mismatched_complete_ca_material_fails_closed(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    ca.ensure_signing_material(first)
    ca.ensure_signing_material(second)
    original_signer = (first / "signer.p12").read_bytes()
    (first / "ca.pem").write_bytes((second / "ca.pem").read_bytes())

    with pytest.raises(RuntimeError, match="invalid Filestead Sign CA material"):
        ca.ensure_signing_material(first)

    assert (first / "signer.p12").read_bytes() == original_signer


def _write_material_with_invalid_profile(ca_dir, passphrase, profile):
    original_ca = x509.load_pem_x509_certificate((ca_dir / "ca.pem").read_bytes())
    ca_key = serialization.load_pem_private_key(
        (ca_dir / "ca_key.pem").read_bytes(), password=None
    )
    signer_key, original_signer, _chain = pkcs12.load_key_and_certificates(
        (ca_dir / "signer.p12").read_bytes(), passphrase
    )
    assert signer_key is not None and original_signer is not None
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_not_after = now + datetime.timedelta(days=3650)
    invalid_ca = profile == "ca_not_ca"
    ca_builder = (
        x509.CertificateBuilder()
        .subject_name(original_ca.subject)
        .issuer_name(original_ca.subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(ca_not_after)
        .add_extension(
            x509.BasicConstraints(
                ca=not invalid_ca,
                path_length=0 if not invalid_ca else None,
            ),
            critical=True,
        )
        .add_extension(ca._no_usage(key_cert_sign=True, crl_sign=True), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
    )
    if profile == "ca_unsupported_critical_extension":
        ca_builder = ca_builder.add_extension(
            x509.UnrecognizedExtension(
                ObjectIdentifier("1.3.6.1.4.1.55555.10"), b"\x05\x00"
            ),
            critical=True,
        )
    profiled_ca = ca_builder.sign(ca_key, hashes.SHA256())

    signer_is_ca = profile == "signer_is_ca"
    signer_cannot_sign = profile == "signer_cannot_sign"
    signer_not_after = ca_not_after + (
        datetime.timedelta(days=1)
        if profile == "signer_outlives_ca"
        else -datetime.timedelta(days=1)
    )
    signer_usage = (
        ca._no_usage(key_cert_sign=True, crl_sign=True)
        if signer_cannot_sign
        else ca._no_usage(digital_signature=True, content_commitment=True)
    )
    signer_builder = (
        x509.CertificateBuilder()
        .subject_name(original_signer.subject)
        .issuer_name(profiled_ca.subject)
        .public_key(signer_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(signer_not_after)
        .add_extension(
            x509.BasicConstraints(
                ca=signer_is_ca,
                path_length=0 if signer_is_ca else None,
            ),
            critical=True,
        )
        .add_extension(signer_usage, critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(signer_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(
                signer_key.public_key()
                if profile == "signer_wrong_aki"
                else ca_key.public_key()
            ),
            critical=False,
        )
    )
    if profile == "signer_unsupported_critical_extension":
        signer_builder = signer_builder.add_extension(
            x509.UnrecognizedExtension(
                ObjectIdentifier("1.3.6.1.4.1.55555.11"), b"\x05\x00"
            ),
            critical=True,
        )
    profiled_signer = signer_builder.sign(ca_key, hashes.SHA256())
    (ca_dir / "ca.pem").write_bytes(profiled_ca.public_bytes(serialization.Encoding.PEM))
    (ca_dir / "signer.p12").write_bytes(
        pkcs12.serialize_key_and_certificates(
            name=b"invalid-profile",
            key=signer_key,
            cert=profiled_signer,
            cas=[profiled_ca],
            encryption_algorithm=serialization.BestAvailableEncryption(passphrase),
        )
    )


@pytest.mark.parametrize(
    "profile",
    [
        "ca_not_ca",
        "signer_is_ca",
        "signer_cannot_sign",
        "signer_outlives_ca",
        "signer_wrong_aki",
        "ca_unsupported_critical_extension",
        "signer_unsupported_critical_extension",
    ],
)
def test_invalid_certificate_profiles_fail_closed_without_regeneration(tmp_path, profile):
    ca_dir = tmp_path / "ca"
    _p12_path, passphrase = ca.ensure_signing_material(ca_dir)
    _write_material_with_invalid_profile(ca_dir, passphrase, profile)
    malformed = {name: (ca_dir / name).read_bytes() for name in ca._MATERIAL_NAMES}

    with pytest.raises(RuntimeError, match="invalid Filestead Sign CA material"):
        ca.ensure_signing_material(ca_dir)

    for name in ca._MATERIAL_NAMES:
        assert (ca_dir / name).read_bytes() == malformed[name]


def test_expired_signer_is_atomically_renewed_under_the_existing_ca(
    tmp_path, monkeypatch
):
    ca_dir = tmp_path / "ca"
    real_datetime_module = ca.datetime

    class PastClock:
        @classmethod
        def now(cls, tz=None):
            return datetime.datetime.now(tz) - datetime.timedelta(days=1460)

    monkeypatch.setattr(
        ca,
        "datetime",
        SimpleNamespace(
            datetime=PastClock,
            timezone=datetime.timezone,
            timedelta=datetime.timedelta,
        ),
    )
    old_p12_path, passphrase = ca.ensure_signing_material(ca_dir)
    monkeypatch.setattr(ca, "datetime", real_datetime_module)

    original = {name: (ca_dir / name).read_bytes() for name in ca._MATERIAL_NAMES}
    _old_key, old_cert, _old_chain = pkcs12.load_key_and_certificates(
        original["signer.p12"], passphrase
    )
    assert old_cert is not None
    assert old_cert.not_valid_after_utc < datetime.datetime.now(datetime.timezone.utc)

    renewed_path, renewed_passphrase = ca.ensure_signing_material(ca_dir)
    renewed_bytes = renewed_path.read_bytes()
    _new_key, new_cert, chain = pkcs12.load_key_and_certificates(
        renewed_bytes, renewed_passphrase
    )

    assert renewed_path == old_p12_path
    assert renewed_passphrase == passphrase
    assert renewed_bytes != original["signer.p12"]
    assert (ca_dir / "ca.pem").read_bytes() == original["ca.pem"]
    assert (ca_dir / "ca_key.pem").read_bytes() == original["ca_key.pem"]
    assert (ca_dir / "passphrase").read_bytes() == original["passphrase"]
    assert new_cert is not None
    assert new_cert.not_valid_after_utc > (
        datetime.datetime.now(datetime.timezone.utc) + ca._SIGNER_RENEWAL_WINDOW
    )
    assert chain and chain[0].public_bytes(serialization.Encoding.PEM) == (
        ca_dir / "ca.pem"
    ).read_bytes()

    pdf = FPDF(unit="pt", format="A4")
    pdf.set_font("helvetica", size=14)
    pdf.add_page()
    pdf.cell(0, 20, "Renewed signer regression")
    signed = sign_for_signer(
        bytes(pdf.output()),
        [FieldBox(page=0, x=72, y=520, w=180, h=60, kind="signature")],
        signer_name="Regression Test",
        field_name="FilesteadSign_renewed",
        p12_path=renewed_path,
        passphrase=renewed_passphrase,
        typed_text="Regression Test",
    )
    assert [item["bottom_line"] for item in validate_document(signed.pdf, ca_dir / "ca.pem")] == [
        True
    ]

    ca.ensure_signing_material(ca_dir)
    assert renewed_path.read_bytes() == renewed_bytes
    assert not list(ca_dir.glob(".signer.p12-tmp-*"))


def test_expired_ca_fails_closed_without_replacing_material(tmp_path, monkeypatch):
    ca_dir = tmp_path / "ca"
    ca.ensure_signing_material(ca_dir)
    original = {name: (ca_dir / name).read_bytes() for name in ca._MATERIAL_NAMES}

    class FutureClock:
        @classmethod
        def now(cls, tz=None):
            return datetime.datetime.now(tz) + datetime.timedelta(days=4000)

    monkeypatch.setattr(
        ca,
        "datetime",
        SimpleNamespace(
            datetime=FutureClock,
            timezone=datetime.timezone,
            timedelta=datetime.timedelta,
        ),
    )
    with pytest.raises(RuntimeError, match="CA certificate is not currently valid"):
        ca.ensure_signing_material(ca_dir)

    for name in ca._MATERIAL_NAMES:
        assert (ca_dir / name).read_bytes() == original[name]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits are not enforced on Windows")
def test_generated_ca_material_is_not_world_readable(tmp_path):
    """Anyone who reads ca_key.pem can mint certificates validate_document trusts."""
    ca_dir = tmp_path / "ca"
    ca.ensure_signing_material(ca_dir)

    assert stat.S_IMODE(ca_dir.stat().st_mode) == 0o700
    for name in ("ca_key.pem", "signer.p12", "passphrase"):
        mode = stat.S_IMODE((ca_dir / name).stat().st_mode)
        assert mode == 0o600, f"{name} is {oct(mode)}"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits are not enforced on Windows")
def test_existing_loose_ca_material_is_tightened_on_start(tmp_path):
    """Installations created before the fix must be repaired, not just new ones."""
    ca_dir = tmp_path / "ca"
    ca.ensure_signing_material(ca_dir)
    os.chmod(ca_dir, 0o755)
    for name in ("ca_key.pem", "signer.p12", "passphrase"):
        os.chmod(ca_dir / name, 0o644)

    ca.tighten_permissions(ca_dir)

    assert stat.S_IMODE(ca_dir.stat().st_mode) == 0o700
    for name in ("ca_key.pem", "signer.p12", "passphrase"):
        assert stat.S_IMODE((ca_dir / name).stat().st_mode) == 0o600


# --- finding 5: multi-document envelopes ------------------------------------


def test_second_document_is_visible_to_the_upload_guard():
    """The API guard rejects a second upload; this pins the query it uses."""
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope = env_db.create_envelope(conn, "One doc", "admin")
    assert doc_db.list_documents(conn, envelope["id"]) == []
    doc_db.create_document(conn, envelope["id"], "a.pdf", "ab" * 32, 1, [[595.0, 842.0]], "admin")
    assert len(doc_db.list_documents(conn, envelope["id"])) == 1


# --- follow-up review 2026-07-22 --------------------------------------------


def test_migration_survives_duplicate_signatures():
    """P1-01: a v2 database carrying duplicate signature rows (possible from
    the old concurrency bug) must migrate cleanly to the latest version, not
    brick on the UNIQUE index."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # build a minimal v2 state: run only migrations 001+002
    conn.isolation_level = None
    conn.execute("BEGIN")
    for stmt in db.MIGRATIONS[0] + db.MIGRATIONS[1]:
        conn.execute(stmt)
    conn.execute("PRAGMA user_version = 2")
    conn.execute("COMMIT")
    conn.execute("INSERT INTO envelope (title, created_by) VALUES ('e','admin')")
    conn.execute("INSERT INTO signer (envelope_id, type, display_name) VALUES (1,'nc_user','A')")
    # two signature rows for the SAME signer - the corrupt state
    conn.execute("INSERT INTO signature (signer_id, signed_at) VALUES (1, 'a')")
    conn.execute("INSERT INTO signature (signer_id, signed_at) VALUES (1, 'b')")

    version = db.migrate(conn)  # must not raise

    assert version == len(db.MIGRATIONS)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    # dedup kept exactly one signature and the unique index now holds
    assert conn.execute("SELECT COUNT(*) FROM signature").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO signature (signer_id, signed_at) VALUES (1, 'c')")


def test_migration_is_atomic_on_failure():
    """A migration that fails part-way must roll back entirely (user_version
    unchanged, no half-applied column) so a retry can succeed."""
    conn = sqlite3.connect(":memory:")
    original = list(db.MIGRATIONS)
    try:
        db.MIGRATIONS.append(["ALTER TABLE envelope ADD COLUMN probe TEXT", "SELECT nonexistent"])
        db.migrate(conn)  # applies 001..004 fine, then the bad 005
        raise AssertionError("expected the broken migration to raise")
    except sqlite3.OperationalError:
        pass
    finally:
        db.MIGRATIONS[:] = original
    # the failed step rolled back at the latest shipped version, and 'probe'
    # was not left behind.
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(original)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(envelope)")]
    assert "probe" not in cols


def test_sign_gate_loses_to_a_concurrent_void():
    """P1-02: once the envelope is voided, the signing finalize CAS must
    no-op instead of overwriting the void back to signed/done."""
    conn, envelope, first, _second = envelope_with_two_signers()
    token = signer_db.claim_for_signing(conn, first["id"])
    # a concurrent void lands while the (slow) signing pass is mid-flight
    assert env_db.set_status_if(conn, envelope["id"], "void", "out") is True
    conn.commit()
    # the finalize gate must refuse
    assert signer_db.mark_signed_if_current(conn, first, token) is False
    assert signer_db.get_signer(conn, first["id"])["status"] != "signed"
    assert env_db.get_envelope(conn, envelope["id"])["status"] == "void"


def test_status_cas_is_single_winner():
    """void and done cannot both apply: the second CAS off 'out' no-ops."""
    conn, envelope, _first, _second = envelope_with_two_signers()
    assert env_db.set_status_if(conn, envelope["id"], "void", "out") is True
    assert env_db.set_status_if(conn, envelope["id"], "done", "out") is False
    assert env_db.get_envelope(conn, envelope["id"])["status"] == "void"


def test_send_status_cas_is_single_winner():
    conn = db.connect(":memory:")
    db.migrate(conn)
    envelope = env_db.create_envelope(conn, "Send race", "admin")

    assert env_db.set_status_if(conn, envelope["id"], "out", "draft") is True
    assert env_db.set_status_if(conn, envelope["id"], "out", "draft") is False
    assert env_db.get_envelope(conn, envelope["id"])["status"] == "out"


def test_mark_signed_requires_matching_claim_token():
    conn, _envelope, first, _second = envelope_with_two_signers()
    signer_db.claim_for_signing(conn, first["id"])
    assert signer_db.mark_signed_if_current(conn, first, "wrong-token") is False
    assert signer_db.get_signer(conn, first["id"])["status"] != "signed"


def test_token_revocation_participates_in_callers_transaction():
    conn, _envelope, _first, second = envelope_with_two_signers()
    signer_db.set_token(conn, second["id"], "token-hash", "2099-01-01T00:00:00Z")
    conn.commit()

    signer_db.revoke_token(conn, second["id"])
    assert signer_db.get_signer(conn, second["id"])["token_hash"] is None
    conn.rollback()

    restored = signer_db.get_signer(conn, second["id"])
    assert restored["token_hash"] == "token-hash"
    assert restored["token_expires_at"] == "2099-01-01T00:00:00Z"


def test_token_reissue_requires_current_idle_task_token_and_out_envelope():
    conn, envelope, first, second = envelope_with_two_signers()
    signer_db.set_token(conn, second["id"], "old-hash", "2099-01-01T00:00:00Z")
    conn.commit()

    # A future signer's link is intentionally rotated when their turn starts,
    # so mailing a manual replacement now would only create a doomed link.
    assert not signer_db.replace_token_if_current_and_out(
        conn, second["id"], "old-hash", "early-hash", "2099-01-02T00:00:00Z"
    )
    conn.rollback()
    signer_db.set_status(conn, first["id"], "signed")
    signer_db.set_status(conn, second["id"], "notified")
    conn.commit()

    assert signer_db.replace_token_if_current_and_out(
        conn, second["id"], "old-hash", "new-hash", "2099-01-02T00:00:00Z"
    )
    conn.commit()
    assert not signer_db.replace_token_if_current_and_out(
        conn, second["id"], "old-hash", "stale-hash", "2099-01-03T00:00:00Z"
    )
    conn.rollback()

    claim = signer_db.claim_for_signing(conn, second["id"])
    assert claim is not None
    assert not signer_db.replace_token_if_current_and_out(
        conn, second["id"], "new-hash", "racing-hash", "2099-01-03T00:00:00Z"
    )
    conn.rollback()
    signer_db.release_claim(conn, second["id"], claim)

    assert env_db.set_status_if(conn, envelope["id"], "void", "out")
    assert not signer_db.replace_token_if_current_and_out(
        conn, second["id"], "new-hash", "revived-hash", "2099-01-04T00:00:00Z"
    )
    assert signer_db.get_signer(conn, second["id"])["token_hash"] == "new-hash"


def test_verification_code_reservation_has_only_one_cooldown_winner():
    conn, _envelope, _first, second = envelope_with_two_signers()
    signer_db.set_token(conn, second["id"], "current-token", "2099-01-01T00:00:00Z")
    conn.commit()

    assert signer_db.reserve_verification_code(
        conn,
        second["id"],
        "current-token",
        "first-hash",
        "2026-08-06T12:10:00Z",
        "2026-08-06T12:00:00Z",
        "2026-08-06T11:59:00Z",
    )
    conn.commit()
    assert not signer_db.reserve_verification_code(
        conn,
        second["id"],
        "current-token",
        "second-hash",
        "2026-08-06T12:10:01Z",
        "2026-08-06T12:00:01Z",
        "2026-08-06T11:59:01Z",
    )
    conn.rollback()

    signer = signer_db.get_signer(conn, second["id"])
    assert signer["verification_code_hash"] == "first-hash"
    assert signer["verification_code_sent_at"] == "2026-08-06T12:00:00Z"


def test_verification_code_reservation_requires_current_live_token():
    conn, envelope, first, second = envelope_with_two_signers()
    signer_db.set_token(conn, second["id"], "old-token", "2099-01-01T00:00:00Z")
    signer_db.set_status(conn, first["id"], "signed")
    signer_db.set_status(conn, second["id"], "notified")
    conn.commit()

    assert signer_db.replace_token_if_current_and_out(
        conn,
        second["id"],
        "old-token",
        "new-token",
        "2099-01-02T00:00:00Z",
    )
    conn.commit()
    assert not signer_db.reserve_verification_code(
        conn,
        second["id"],
        "old-token",
        "code-bound-to-old-token",
        "2099-01-01T00:10:00Z",
        "2099-01-01T00:00:00Z",
        "2098-12-31T23:59:00Z",
    )
    conn.rollback()
    assert signer_db.get_signer(conn, second["id"])["verification_code_hash"] is None

    assert env_db.set_status_if(conn, envelope["id"], "void", "out")
    conn.commit()
    assert not signer_db.reserve_verification_code(
        conn,
        second["id"],
        "new-token",
        "code-after-void",
        "2099-01-01T00:10:00Z",
        "2099-01-01T00:00:00Z",
        "2098-12-31T23:59:00Z",
    )
    conn.rollback()
    assert signer_db.get_signer(conn, second["id"])["verification_code_hash"] is None


def test_stale_verification_attempt_cannot_confirm_or_damage_new_code():
    conn, _envelope, _first, second = envelope_with_two_signers()
    signer_db.set_token(conn, second["id"], "current-token", "2099-01-01T00:00:00Z")
    first_expiry = "2026-08-06T12:10:00Z"
    second_expiry = "2026-08-06T12:20:00Z"
    assert signer_db.reserve_verification_code(
        conn,
        second["id"],
        "current-token",
        "first-hash",
        first_expiry,
        "2026-08-06T12:00:00Z",
        "2026-08-06T11:59:00Z",
    )
    conn.execute(
        "UPDATE signer SET verification_code_sent_at = NULL WHERE id = ?",
        (second["id"],),
    )
    assert signer_db.reserve_verification_code(
        conn,
        second["id"],
        "current-token",
        "second-hash",
        second_expiry,
        "2026-08-06T12:10:01Z",
        "2026-08-06T12:09:01Z",
    )
    conn.commit()

    assert not signer_db.verify_email_and_replace_token_if_code_current(
        conn,
        second["id"],
        "first-hash",
        first_expiry,
        "current-token",
        "upgraded-token",
        "2026-08-06T12:05:00Z",
    )
    assert (
        signer_db.record_failed_verification_attempt_if_current(
            conn,
            second["id"],
            "first-hash",
            first_expiry,
            "2026-08-06T12:05:00Z",
            5,
        )
        is None
    )
    current = signer_db.get_signer(conn, second["id"])
    assert current["verification_code_hash"] == "second-hash"
    assert current["verification_attempts"] == 0
    assert current["email_verified_at"] is None
    assert current["token_hash"] == "current-token"
