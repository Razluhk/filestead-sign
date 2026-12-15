import base64
from datetime import datetime, timezone
from io import BytesIO

import pytest
from fpdf import FPDF
from PIL import Image
from pyhanko.pdf_utils.reader import PdfFileReader

from filestead_sign.core import ca
from filestead_sign.core import signing as core_signing
from filestead_sign.core.signing import (
    MAX_TEXT_STAMP_PIXELS,
    MAX_TEXT_STAMP_SIDE,
    FieldBox,
    _field_date_text,
    _text_image,
    sign_for_signer,
    validate_document,
)

# 1x1 red PNG
RED_DOT_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture(scope="module")
def material(tmp_path_factory):
    ca_dir = tmp_path_factory.mktemp("ca")
    p12, passphrase = ca.ensure_signing_material(ca_dir)
    return ca_dir, p12, passphrase


def build_pdf() -> bytes:
    pdf = FPDF(unit="pt", format="A4")
    pdf.set_font("helvetica", size=14)
    pdf.add_page()
    pdf.cell(0, 20, "Filestead Sign MVP test contract, page 1")
    pdf.add_page()
    pdf.cell(0, 20, "Filestead Sign MVP test contract, page 2")
    return bytes(pdf.output())


def test_material_is_created_once(material):
    ca_dir, p12, passphrase = material
    assert p12.exists() and passphrase
    p12_again, passphrase_again = ca.ensure_signing_material(ca_dir)
    assert p12_again == p12 and passphrase_again == passphrase


def test_two_signers_sequentially_both_valid(material):
    ca_dir, p12, passphrase = material
    original = build_pdf()

    first = sign_for_signer(
        original,
        [
            FieldBox(page=0, x=72, y=520, w=180, h=60, kind="signature"),
            FieldBox(page=0, x=300, y=520, w=140, h=28, kind="date"),
        ],
        signer_name="Anna Admin",
        field_name="FilesteadSign_env1_s1",
        p12_path=p12,
        passphrase=passphrase,
        typed_text="Anna Admin",
    )
    report1 = validate_document(first.pdf, ca_dir / "ca.pem")
    assert [r["bottom_line"] for r in report1] == [True]
    assert len(first.cert_fingerprint) == 64

    second = sign_for_signer(
        first.pdf,
        [FieldBox(page=1, x=72, y=520, w=180, h=60, kind="signature")],
        signer_name="Bernd Beispiel",
        field_name="FilesteadSign_env1_s2",
        p12_path=p12,
        passphrase=passphrase,
        image_png=RED_DOT_PNG,
    )
    report2 = validate_document(second.pdf, ca_dir / "ca.pem")
    assert len(report2) == 2
    assert all(r["bottom_line"] for r in report2), report2
    assert {r["field"] for r in report2} == {"FilesteadSign_env1_s1", "FilesteadSign_env1_s2"}


def test_signature_uses_pades_subfilter(material):
    _, p12, passphrase = material
    result = sign_for_signer(
        build_pdf(),
        [FieldBox(page=0, x=72, y=520, w=180, h=60, kind="signature")],
        signer_name="Test Person",
        field_name="FilesteadSign_pades",
        p12_path=p12,
        passphrase=passphrase,
        typed_text="Test Person",
    )

    reader = PdfFileReader(BytesIO(result.pdf))
    signature = reader.embedded_signatures[0]
    assert str(signature.sig_object["/SubFilter"]) == "/ETSI.CAdES.detached"


def test_date_field_is_written_the_german_way():
    """A `date` field stands in for the "Ort, Datum" line, so it carries a
    date, not the UTC timestamp the appearance used to print."""
    written = _field_date_text(datetime(2026, 8, 6, 10, 34, tzinfo=timezone.utc))
    assert written == "06.08.2026"


def test_date_field_uses_the_signer_side_day_not_the_utc_day():
    """The regression this guards: taken from UTC, anyone signing after
    22:00 German time would get the previous day's date onto a contract."""
    late_evening = datetime(2026, 8, 6, 22, 30, tzinfo=timezone.utc)
    assert late_evening.strftime("%d.%m.%Y") == "06.08.2026"
    assert _field_date_text(late_evening) == "07.08.2026"


def test_an_unavailable_timezone_falls_back_instead_of_failing_the_pass(monkeypatch):
    monkeypatch.setattr(core_signing, "DISPLAY_TIMEZONE", "Nowhere/Atlantis")
    assert _field_date_text(datetime(2026, 8, 6, 10, 34, tzinfo=timezone.utc)) == "06.08.2026"


def test_the_signers_own_zone_wins_over_the_configured_one():
    """What the browser reported is closer to the truth than the operator's
    default, so a signer in Auckland gets their own day."""
    late_evening = datetime(2026, 8, 6, 22, 30, tzinfo=timezone.utc)
    assert _field_date_text(late_evening, "UTC") == "06.08.2026"
    assert _field_date_text(late_evening, "Pacific/Auckland") == "07.08.2026"
    assert _field_date_text(late_evening, "America/Los_Angeles") == "06.08.2026"


def test_a_zone_this_server_does_not_know_falls_back_to_the_configured_one():
    """A browser reporting a zone missing from this platform's database must
    not be able to refuse a signature."""
    assert (
        _field_date_text(datetime(2026, 8, 6, 22, 30, tzinfo=timezone.utc), "Mars/Olympus")
        == "07.08.2026"
    )


def test_signer_without_signature_field_rejected(material):
    _, p12, passphrase = material
    with pytest.raises(ValueError):
        sign_for_signer(
            build_pdf(),
            [FieldBox(page=0, x=1, y=1, w=10, h=10, kind="date")],
            signer_name="X",
            field_name="F",
            p12_path=p12,
            passphrase=passphrase,
        )


def test_text_stamp_raster_is_bounded_and_transparent():
    image = Image.open(BytesIO(_text_image("[TESTPERSON]", 1_000_000, 1_000_000)))

    assert image.mode == "RGBA"
    assert image.width <= MAX_TEXT_STAMP_SIDE
    assert image.height <= MAX_TEXT_STAMP_SIDE
    assert image.width * image.height <= MAX_TEXT_STAMP_PIXELS
    assert image.getchannel("A").getextrema() == (0, 255)

    long_name = Image.open(BytesIO(_text_image("W" * 200, 180, 60)))
    alpha_bounds = long_name.getchannel("A").getbbox()
    assert alpha_bounds is not None
    assert alpha_bounds[0] > 0
    assert alpha_bounds[1] > 0
    assert alpha_bounds[2] < long_name.width
    assert alpha_bounds[3] < long_name.height
