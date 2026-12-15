"""App-level signing certificate management (decision D6).

v1 uses one active app signing certificate issued by a self-generated CA.
The signer is renewed under the same trust root before expiry. The material
lives in <data_dir>/ca/ and is created on first use:

    ca.pem       CA certificate (trust root for validation)
    ca_key.pem   CA private key (kept for the later AES per-user stage)
    signer.p12   app signing key + cert + chain
    passphrase   random PKCS#12 passphrase (bytes, no newline)

NOT QES/AES: this proves document integrity and signing time (SES level),
it does not certify a person's legal identity.
"""
from __future__ import annotations

import datetime
import logging
import os
import secrets
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtensionOID, NameOID


def _write_secret(path: Path, data: bytes) -> None:
    """Write key material readable by the owner only.

    The default umask would leave these world-readable inside the container.
    Anyone who reads ca_key.pem can mint certificates that validate_document
    reports as trusted, so this is the difference between one compromised
    account and a forgeable trust root. os.chmod is a near no-op on Windows;
    the container runtime is Linux, dev boxes are not the threat model.
    """
    path.write_bytes(data)
    os.chmod(path, 0o600)


def _name(common_name: str) -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Filestead Sign"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )


def _no_usage(**overrides: bool) -> x509.KeyUsage:
    flags = dict(
        digital_signature=False,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=False,
        crl_sign=False,
        encipher_only=False,
        decipher_only=False,
    )
    flags.update(overrides)
    return x509.KeyUsage(**flags)


logger = logging.getLogger(__name__)

_GENERATION_LOCK = threading.Lock()
_MATERIAL_NAMES = ("ca.pem", "ca_key.pem", "signer.p12", "passphrase")
_SIGNER_LIFETIME = datetime.timedelta(days=1095)
_SIGNER_RENEWAL_WINDOW = datetime.timedelta(days=30)
_ALLOWED_CRITICAL_EXTENSIONS = frozenset(
    (ExtensionOID.BASIC_CONSTRAINTS, ExtensionOID.KEY_USAGE)
)


class _MaterialValidityError(ValueError):
    """Structurally valid material that cannot safely be used at this time."""


class _IncompleteMaterialError(RuntimeError):
    """Material may be damaged, or another thread may still be publishing it."""


@dataclass(frozen=True)
class _MaterialState:
    p12_path: Path
    passphrase: bytes
    ca_cert: x509.Certificate
    ca_key: object
    signer_renewal_due: bool


def _public_key_bytes(key: object) -> bytes:
    return key.public_bytes(  # type: ignore[attr-defined]
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def _validate_certificate_profiles(
    ca_cert: x509.Certificate, signer_cert: x509.Certificate
) -> None:
    """Enforce the certificate roles that the signing and validation paths require."""
    for role, certificate in (("CA", ca_cert), ("signer", signer_cert)):
        unexpected = sorted(
            extension.oid.dotted_string
            for extension in certificate.extensions
            if extension.critical
            and extension.oid not in _ALLOWED_CRITICAL_EXTENSIONS
        )
        if unexpected:
            raise ValueError(
                f"{role} certificate has unsupported critical extensions: "
                + ", ".join(unexpected)
            )

    ca_constraints = ca_cert.extensions.get_extension_for_class(x509.BasicConstraints)
    if (
        not ca_constraints.critical
        or not ca_constraints.value.ca
        or ca_constraints.value.path_length != 0
    ):
        raise ValueError("CA certificate has an invalid basic-constraints profile")
    ca_usage = ca_cert.extensions.get_extension_for_class(x509.KeyUsage)
    if not ca_usage.critical or not ca_usage.value.key_cert_sign or not ca_usage.value.crl_sign:
        raise ValueError("CA certificate cannot issue the configured signer")

    signer_constraints = signer_cert.extensions.get_extension_for_class(
        x509.BasicConstraints
    )
    if not signer_constraints.critical or signer_constraints.value.ca:
        raise ValueError("signer certificate is not an end-entity certificate")
    signer_usage = signer_cert.extensions.get_extension_for_class(x509.KeyUsage)
    if (
        not signer_usage.critical
        or not signer_usage.value.digital_signature
        or not signer_usage.value.content_commitment
        or signer_usage.value.key_cert_sign
        or signer_usage.value.crl_sign
    ):
        raise ValueError("signer certificate has invalid key usage")
    if (
        signer_cert.not_valid_before_utc < ca_cert.not_valid_before_utc
        or signer_cert.not_valid_after_utc > ca_cert.not_valid_after_utc
    ):
        raise ValueError("signer validity is outside the CA validity period")

    ca_ski = ca_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
    expected_ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_cert.public_key())
    signer_ski = signer_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
    expected_signer_ski = x509.SubjectKeyIdentifier.from_public_key(
        signer_cert.public_key()
    )
    signer_aki = signer_cert.extensions.get_extension_for_class(
        x509.AuthorityKeyIdentifier
    ).value
    if ca_ski.digest != expected_ca_ski.digest or signer_ski.digest != expected_signer_ski.digest:
        raise ValueError("certificate subject key identifier does not match its public key")
    if signer_aki.key_identifier != ca_ski.digest:
        raise ValueError("signer authority key identifier does not match the CA")


def _validate_material(
    ca_dir: Path, p12_path: Path, passphrase: bytes
) -> tuple[x509.Certificate, object, bool]:
    """Reject complete-looking material that is damaged or internally inconsistent."""
    try:
        ca_cert = x509.load_pem_x509_certificate((ca_dir / "ca.pem").read_bytes())
        ca_key = serialization.load_pem_private_key(
            (ca_dir / "ca_key.pem").read_bytes(),
            password=None,
        )
        signer_key, signer_cert, chain = pkcs12.load_key_and_certificates(
            p12_path.read_bytes(),
            passphrase,
        )
        if signer_key is None or signer_cert is None:
            raise ValueError("PKCS#12 has no signing identity")
        if _public_key_bytes(ca_key.public_key()) != _public_key_bytes(ca_cert.public_key()):
            raise ValueError("CA certificate and private key do not match")
        if _public_key_bytes(signer_key.public_key()) != _public_key_bytes(
            signer_cert.public_key()
        ):
            raise ValueError("signer certificate and private key do not match")
        if ca_cert.subject != ca_cert.issuer or signer_cert.issuer != ca_cert.subject:
            raise ValueError("certificate issuer does not match the trust root")
        _validate_certificate_profiles(ca_cert, signer_cert)
        if not any(
            certificate.fingerprint(hashes.SHA256()) == ca_cert.fingerprint(hashes.SHA256())
            for certificate in chain
        ):
            raise ValueError("PKCS#12 does not contain the configured trust root")
        ca_public_key = ca_cert.public_key()
        ca_public_key.verify(  # type: ignore[attr-defined]
            ca_cert.signature,
            ca_cert.tbs_certificate_bytes,
            padding.PKCS1v15(),
            ca_cert.signature_hash_algorithm,
        )
        ca_public_key.verify(  # type: ignore[attr-defined]
            signer_cert.signature,
            signer_cert.tbs_certificate_bytes,
            padding.PKCS1v15(),
            signer_cert.signature_hash_algorithm,
        )
        now = datetime.datetime.now(datetime.timezone.utc)
        if ca_cert.not_valid_before_utc > now or ca_cert.not_valid_after_utc <= now:
            raise _MaterialValidityError(
                "Filestead Sign CA certificate is not currently valid; "
                "perform a planned trust-root rotation"
            )
        if signer_cert.not_valid_before_utc > now:
            raise _MaterialValidityError(
                "Filestead Sign signer certificate is not yet valid; check the system clock"
            )
        renewal_due = signer_cert.not_valid_after_utc <= now + _SIGNER_RENEWAL_WINDOW
        return ca_cert, ca_key, renewal_due
    except _MaterialValidityError as exc:
        raise RuntimeError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - every parse/coherence failure is fatal
        raise RuntimeError(
            "invalid Filestead Sign CA material; restore the complete set from backup"
        ) from exc


def tighten_permissions(ca_dir: Path) -> None:
    """Re-apply owner-only permissions to material written before this was enforced.

    Installations created earlier hold world-readable key material. Fixing only
    new directories would leave exactly the deployments that already carry a
    signing history exposed.
    """
    if not ca_dir.exists():
        return
    try:
        os.chmod(ca_dir, 0o700)
        for name in ("ca_key.pem", "signer.p12", "passphrase"):
            path = ca_dir / name
            if path.exists():
                os.chmod(path, 0o600)
    except OSError:
        logger.warning("could not tighten permissions on %s", ca_dir, exc_info=True)


def _existing_material(ca_dir: Path) -> _MaterialState | None:
    """Complete material only. `passphrase` is written last and therefore
    acts as the commit marker for a finished generation."""
    present = {name for name in _MATERIAL_NAMES if (ca_dir / name).exists()}
    if not present:
        return None
    missing = set(_MATERIAL_NAMES) - present
    if missing:
        names = ", ".join(sorted(missing))
        raise _IncompleteMaterialError(
            f"incomplete Filestead Sign CA material (missing: {names}); restore it from backup"
        )
    p12_path = ca_dir / "signer.p12"
    pw_path = ca_dir / "passphrase"
    passphrase = pw_path.read_bytes().strip()
    if not passphrase:
        raise RuntimeError(
            "invalid Filestead Sign CA material (empty passphrase); restore it from backup"
        )
    ca_cert, ca_key, renewal_due = _validate_material(ca_dir, p12_path, passphrase)
    return _MaterialState(
        p12_path=p12_path,
        passphrase=passphrase,
        ca_cert=ca_cert,
        ca_key=ca_key,
        signer_renewal_due=renewal_due,
    )


def ensure_signing_material(ca_dir: Path) -> tuple[Path, bytes]:
    """Return (signer_p12_path, passphrase); generate everything on first call.

    Generation must not interleave: requests are served from a threadpool,
    so two first-time callers could otherwise write halves of two different
    key pairs into the same directory (a cert that does not match its key).
    The lock serializes generation, files are built in a temp directory and
    moved into place atomically, and `passphrase` lands last so a partially
    written directory is never mistaken for finished material.
    """
    try:
        ready = _existing_material(ca_dir)
    except _IncompleteMaterialError:
        # A first-time generator publishes four atomically written files in
        # sequence while holding the lock. A caller arriving in that tiny
        # window must wait and re-check, not misdiagnose the set as damaged.
        ready = None
    if ready and not ready.signer_renewal_due:
        return ready.p12_path, ready.passphrase

    with _GENERATION_LOCK:
        ready = _existing_material(ca_dir)
        if ready:
            if ready.signer_renewal_due:
                return _renew_signer(ca_dir, ready)
            return ready.p12_path, ready.passphrase
        return _generate(ca_dir)


def _signer_pkcs12(
    ca_cert: x509.Certificate,
    ca_key: object,
    passphrase: bytes,
    now: datetime.datetime,
) -> bytes:
    """Issue a fresh app signer under the existing trust root."""
    not_valid_after = min(now + _SIGNER_LIFETIME, ca_cert.not_valid_after_utc)
    if not_valid_after <= now + _SIGNER_RENEWAL_WINDOW:
        raise RuntimeError(
            "Filestead Sign CA certificate expires too soon to renew the signer; "
            "perform a planned trust-root rotation"
        )

    signer_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    signer_cert = (
        x509.CertificateBuilder()
        .subject_name(_name("Filestead Sign Document Signer"))
        .issuer_name(ca_cert.subject)
        .public_key(signer_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(not_valid_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            _no_usage(digital_signature=True, content_commitment=True), critical=True
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(signer_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),  # type: ignore[attr-defined]
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())  # type: ignore[arg-type]
    )
    return pkcs12.serialize_key_and_certificates(
        name=b"filestead-sign-signer",
        key=signer_key,
        cert=signer_cert,
        cas=[ca_cert],
        encryption_algorithm=serialization.BestAvailableEncryption(passphrase),
    )


def _renew_signer(ca_dir: Path, state: _MaterialState) -> tuple[Path, bytes]:
    """Atomically renew only the app signer while preserving the historical CA."""
    tmp_path = ca_dir / f".signer.p12-tmp-{os.getpid()}-{threading.get_ident()}"
    try:
        renewed = _signer_pkcs12(
            state.ca_cert,
            state.ca_key,
            state.passphrase,
            datetime.datetime.now(datetime.timezone.utc),
        )
        _write_secret(tmp_path, renewed)
        _validate_material(ca_dir, tmp_path, state.passphrase)
        os.replace(tmp_path, state.p12_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    logger.info("renewed Filestead Sign app signer under the existing trust root")
    return state.p12_path, state.passphrase


def _generate(ca_dir: Path) -> tuple[Path, bytes]:
    ca_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(ca_dir, 0o700)
    tmp_dir = ca_dir.parent / f".{ca_dir.name}-tmp-{os.getpid()}-{threading.get_ident()}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    # The material is unprotected for the moment between write and chmod if the
    # directory itself is traversable, so close the directory first.
    tmp_dir.mkdir(parents=True, mode=0o700)

    now = datetime.datetime.now(datetime.timezone.utc)
    passphrase = secrets.token_urlsafe(24).encode()

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(_name("Filestead Sign CA"))
        .issuer_name(_name("Filestead Sign CA"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_no_usage(key_cert_sign=True, crl_sign=True), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    # ca.pem is the public trust root - validators need it, it holds no secret.
    (tmp_dir / "ca.pem").write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    _write_secret(
        tmp_dir / "ca_key.pem",
        ca_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    _write_secret(
        tmp_dir / "signer.p12",
        _signer_pkcs12(ca_cert, ca_key, passphrase, now),
    )
    _write_secret(tmp_dir / "passphrase", passphrase)

    # passphrase last: it is what _existing_material treats as "complete".
    for name in ("ca.pem", "ca_key.pem", "signer.p12", "passphrase"):
        os.replace(tmp_dir / name, ca_dir / name)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    ready = _existing_material(ca_dir)
    if ready is None:  # pragma: no cover - passphrase was just published as commit marker
        raise RuntimeError("generated Filestead Sign CA material was not published")
    return ready.p12_path, ready.passphrase
