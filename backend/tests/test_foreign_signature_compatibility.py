"""Compatibility test for a pre-existing signature from an independent CA.

All documents, keys and certificates are generated locally for this test.
The foreign signature is deliberately applied without Filestead Sign product code;
Filestead Sign then adds its own signature as a second incremental PDF revision.
"""

from __future__ import annotations

import datetime
import hashlib
from io import BytesIO
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from fpdf import FPDF
from pyhanko.keys import load_cert_from_pemder
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign import fields, signers
from pyhanko.sign.validation import validate_pdf_signature
from pyhanko.sign.validation.pdf_embedded import EmbeddedPdfSignature
from pyhanko.sign.validation.status import SignatureCoverageLevel
from pyhanko_certvalidator import ValidationContext

from filestead_sign.core import ca
from filestead_sign.core.signing import FieldBox, sign_for_signer, validate_document

FOREIGN_FIELD = "Foreign_Test_Signature"
APP_FIELD = "FilesteadSign_Test_Signature"


def _name(organization: str, common_name: str) -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, organization),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )


def _key_usage(**overrides: bool) -> x509.KeyUsage:
    flags = {
        "digital_signature": False,
        "content_commitment": False,
        "key_encipherment": False,
        "data_encipherment": False,
        "key_agreement": False,
        "key_cert_sign": False,
        "crl_sign": False,
        "encipher_only": False,
        "decipher_only": False,
    }
    flags.update(overrides)
    return x509.KeyUsage(**flags)


def _create_foreign_signing_material(directory: Path) -> tuple[Path, Path, bytes]:
    """Create a separate test CA and PKCS#12 signer without using app CA code."""
    directory.mkdir()
    now = datetime.datetime.now(datetime.timezone.utc)
    passphrase = b"local-foreign-test-passphrase"

    root_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    root_name = _name("[FOREIGN TEST CA]", "Independent PDF Test Root")
    root_cert = (
        x509.CertificateBuilder()
        .subject_name(root_name)
        .issuer_name(root_name)
        .public_key(root_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_key_usage(key_cert_sign=True, crl_sign=True), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()),
            critical=False,
        )
        .sign(root_key, hashes.SHA256())
    )

    signer_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signer_name = _name("[FOREIGN TEST SIGNER]", "Independent Document Signer")
    signer_cert = (
        x509.CertificateBuilder()
        .subject_name(signer_name)
        .issuer_name(root_cert.subject)
        .public_key(signer_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=90))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            _key_usage(digital_signature=True, content_commitment=True),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(signer_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()),
            critical=False,
        )
        .sign(root_key, hashes.SHA256())
    )

    root_path = directory / "foreign_root.pem"
    p12_path = directory / "foreign_signer.p12"
    root_path.write_bytes(root_cert.public_bytes(serialization.Encoding.PEM))
    p12_path.write_bytes(
        pkcs12.serialize_key_and_certificates(
            name=b"foreign-test-signer",
            key=signer_key,
            cert=signer_cert,
            cas=[root_cert],
            encryption_algorithm=serialization.BestAvailableEncryption(passphrase),
        )
    )
    return root_path, p12_path, passphrase


def _german_test_document() -> bytes:
    pdf = FPDF(unit="pt", format="A4")
    pdf.set_title("Synthetische Vereinbarung fuer Fremdsignaturtest")
    pdf.set_author("[TESTORGANISATION]")
    pdf.add_page()
    pdf.set_font("helvetica", "B", 16)
    pdf.cell(0, 24, "Synthetische deutsche Testvereinbarung")
    pdf.ln(36)
    pdf.set_x(pdf.l_margin)
    pdf.set_font("helvetica", size=11)
    for line in (
        "Zwischen [TESTPARTEI A] und [TESTPARTEI B] wird Folgendes vereinbart:",
        "1. Dieses Dokument enthaelt ausschliesslich kuenstliche Testdaten.",
        "2. Beide Signaturen dienen nur dem technischen Kompatibilitaetstest.",
        "3. Es entstehen keine Rechte oder Pflichten fuer reale Personen.",
    ):
        pdf.multi_cell(0, 18, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def _apply_foreign_signature(pdf_bytes: bytes, p12_path: Path, passphrase: bytes) -> bytes:
    writer = IncrementalPdfFileWriter(BytesIO(pdf_bytes))
    fields.append_signature_field(
        writer,
        fields.SigFieldSpec(
            sig_field_name=FOREIGN_FIELD,
            on_page=0,
            box=(54, 92, 244, 148),
        ),
    )
    signer = signers.SimpleSigner.load_pkcs12(str(p12_path), passphrase=passphrase)
    pdf_signer = signers.PdfSigner(
        signers.PdfSignatureMetadata(
            field_name=FOREIGN_FIELD,
            reason="Independent local compatibility test",
            location="[TESTORT]",
        ),
        signer=signer,
    )
    return pdf_signer.sign_pdf(writer).getvalue()


def _signature(pdf_bytes: bytes, field_name: str) -> EmbeddedPdfSignature:
    reader = PdfFileReader(BytesIO(pdf_bytes))
    signatures = {signature.field_name: signature for signature in reader.embedded_signatures}
    return signatures[field_name]


def _byte_range(signature: EmbeddedPdfSignature) -> tuple[int, int, int, int]:
    result = tuple(int(value) for value in signature.byte_range)
    assert len(result) == 4
    return result


def _assert_well_formed_byte_range(
    pdf_bytes: bytes,
    byte_range: tuple[int, int, int, int],
    *,
    signed_revision_length: int,
) -> None:
    first_offset, first_length, second_offset, second_length = byte_range
    assert first_offset == 0
    assert first_length > 0
    assert second_offset > first_length
    assert second_length > 0
    assert second_offset + second_length == signed_revision_length
    assert signed_revision_length <= len(pdf_bytes)


def _signed_bytes_digest(pdf_bytes: bytes, byte_range: tuple[int, int, int, int]) -> str:
    first_offset, first_length, second_offset, second_length = byte_range
    signed_bytes = (
        pdf_bytes[first_offset : first_offset + first_length]
        + pdf_bytes[second_offset : second_offset + second_length]
    )
    return hashlib.sha256(signed_bytes).hexdigest()


def _validation_status(pdf_bytes: bytes, field_name: str, trust_root: Path):
    signature = _signature(pdf_bytes, field_name)
    context = ValidationContext(
        trust_roots=[load_cert_from_pemder(str(trust_root))],
        allow_fetching=False,
    )
    return signature, validate_pdf_signature(signature, context)


@pytest.fixture(scope="module")
def independent_material(tmp_path_factory):
    root = tmp_path_factory.mktemp("foreign-signature-compatibility")
    foreign_material = _create_foreign_signing_material(root / "foreign")
    app_directory = root / "app"
    app_p12, app_passphrase = ca.ensure_signing_material(app_directory)

    foreign_root, foreign_p12, foreign_passphrase = foreign_material
    foreign_root_cert = x509.load_pem_x509_certificate(foreign_root.read_bytes())
    app_root_cert = x509.load_pem_x509_certificate((app_directory / "ca.pem").read_bytes())
    assert foreign_root_cert.fingerprint(hashes.SHA256()) != app_root_cert.fingerprint(
        hashes.SHA256()
    )

    return (
        foreign_root,
        foreign_p12,
        foreign_passphrase,
        app_directory,
        app_p12,
        app_passphrase,
    )


def test_filestead_sign_preserves_foreign_signature_and_uses_its_own_trust_root(
    independent_material,
):
    (
        foreign_root,
        foreign_p12,
        foreign_passphrase,
        app_directory,
        app_p12,
        app_passphrase,
    ) = independent_material
    original = _german_test_document()

    foreign_signed = _apply_foreign_signature(
        original,
        foreign_p12,
        foreign_passphrase,
    )
    foreign_before, foreign_status_before = _validation_status(
        foreign_signed,
        FOREIGN_FIELD,
        foreign_root,
    )
    foreign_range_before = _byte_range(foreign_before)
    _assert_well_formed_byte_range(
        foreign_signed,
        foreign_range_before,
        signed_revision_length=len(foreign_signed),
    )
    foreign_digest_before = _signed_bytes_digest(foreign_signed, foreign_range_before)
    assert foreign_before.evaluate_signature_coverage() is SignatureCoverageLevel.ENTIRE_FILE
    assert foreign_status_before.intact is True
    assert foreign_status_before.valid is True
    assert foreign_status_before.trusted is True
    assert bool(foreign_status_before.bottom_line) is True

    filestead_sign_result = sign_for_signer(
        foreign_signed,
        [FieldBox(page=0, x=350, y=92, w=190, h=56, kind="signature")],
        signer_name="[FILESTEAD SIGN TEST SIGNER]",
        field_name=APP_FIELD,
        p12_path=app_p12,
        passphrase=app_passphrase,
        typed_text="[FILESTEAD SIGN TEST SIGNER]",
    )
    combined = filestead_sign_result.pdf

    # The second signature is a true incremental update: the complete foreign
    # revision remains an unchanged byte-for-byte prefix of the final document.
    assert len(combined) > len(foreign_signed)
    assert combined[: len(foreign_signed)] == foreign_signed

    foreign_after, foreign_status_after = _validation_status(
        combined,
        FOREIGN_FIELD,
        foreign_root,
    )
    foreign_range_after = _byte_range(foreign_after)
    assert foreign_range_after == foreign_range_before
    _assert_well_formed_byte_range(
        combined,
        foreign_range_after,
        signed_revision_length=len(foreign_signed),
    )
    assert _signed_bytes_digest(combined, foreign_range_after) == foreign_digest_before
    assert foreign_after.evaluate_signature_coverage() is SignatureCoverageLevel.ENTIRE_REVISION
    assert foreign_status_after.intact is True
    assert foreign_status_after.valid is True
    assert foreign_status_after.trusted is True
    assert bool(foreign_status_after.bottom_line) is True

    app_signature, app_status = _validation_status(
        combined,
        APP_FIELD,
        app_directory / "ca.pem",
    )
    app_range = _byte_range(app_signature)
    _assert_well_formed_byte_range(
        combined,
        app_range,
        signed_revision_length=len(combined),
    )
    assert app_signature.evaluate_signature_coverage() is SignatureCoverageLevel.ENTIRE_FILE
    assert app_status.intact is True
    assert app_status.valid is True
    assert app_status.trusted is True
    assert bool(app_status.bottom_line) is True

    # validate_document intentionally receives only the app CA. It therefore
    # confirms the foreign signature's cryptographic integrity but cannot
    # establish trust in the independent foreign certificate chain.
    app_only_report = {
        item["field"]: item for item in validate_document(combined, app_directory / "ca.pem")
    }
    assert set(app_only_report) == {FOREIGN_FIELD, APP_FIELD}
    assert app_only_report[FOREIGN_FIELD] == {
        "field": FOREIGN_FIELD,
        "intact": True,
        "valid": True,
        "trusted": False,
        "bottom_line": False,
    }
    assert app_only_report[APP_FIELD] == {
        "field": APP_FIELD,
        "intact": True,
        "valid": True,
        "trusted": True,
        "bottom_line": True,
    }
