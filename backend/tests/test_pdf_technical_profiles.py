"""Signing compatibility tests for locally generated technical PDF profiles.

These tests deliberately exercise document structure, not the legal meaning
or visual fidelity of real-world German documents. The scan-like fixture is
an image-only page without OCR, and the form fixture contains one simple text
widget. Encrypted PDFs, PDF/A conformance and pre-existing third-party
signatures require separate compatibility tests.
"""

from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path

import pytest
from fpdf import FPDF
from fpdf.enums import DocumentCompliance
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DictionaryObject,
    NameObject,
    TextStringObject,
)

from filestead_sign.core import ca
from filestead_sign.core.signing import FieldBox, sign_for_signer, validate_document


@pytest.fixture(scope="module")
def signing_material(tmp_path_factory):
    ca_dir = tmp_path_factory.mktemp("technical-profile-ca")
    p12_path, passphrase = ca.ensure_signing_material(ca_dir)
    return ca_dir, p12_path, passphrase


def _output(pdf: FPDF) -> bytes:
    return bytes(pdf.output())


def _text_pdf(
    text: str = "Technischer Filestead Sign-Kompatibilitätstest",
    *,
    orientation: str = "P",
    page_format: str | tuple[float, float] = "A4",
) -> bytes:
    pdf = FPDF(unit="pt", format=page_format, orientation=orientation)
    pdf.add_page()
    pdf.set_font("helvetica", size=12)
    pdf.cell(0, 18, text)
    return _output(pdf)


def _geometry(pdf_bytes: bytes) -> list[tuple[float, float, int]]:
    reader = PdfReader(BytesIO(pdf_bytes))
    return [
        (
            float(page.mediabox.width),
            float(page.mediabox.height),
            int(page.get("/Rotate", 0)) % 360,
        )
        for page in reader.pages
    ]


def _assert_geometry_unchanged(
    expected: list[tuple[float, float, int]],
    actual: list[tuple[float, float, int]],
) -> None:
    assert len(actual) == len(expected)
    for actual_page, expected_page in zip(actual, expected, strict=True):
        assert actual_page[0] == pytest.approx(expected_page[0], abs=0.01)
        assert actual_page[1] == pytest.approx(expected_page[1], abs=0.01)
        assert actual_page[2] == expected_page[2]


def _sign_and_assert_valid(
    original: bytes,
    signing_material,
    *,
    field_name: str,
    page: int = 0,
) -> bytes:
    ca_dir, p12_path, passphrase = signing_material
    expected_geometry = _geometry(original)
    width, height, _ = expected_geometry[page]
    field_width = min(180.0, width - 72.0)
    field_height = min(54.0, height - 72.0)

    result = sign_for_signer(
        original,
        [
            FieldBox(
                page=page,
                x=36,
                y=36,
                w=field_width,
                h=field_height,
                kind="signature",
            )
        ],
        signer_name="[TESTPERSON]",
        field_name=field_name,
        p12_path=p12_path,
        passphrase=passphrase,
        typed_text="[TESTPERSON]",
    )

    report = validate_document(result.pdf, ca_dir / "ca.pem")
    assert len(report) == 1
    assert report[0]["field"] == field_name
    assert report[0]["intact"] is True
    assert report[0]["valid"] is True
    assert report[0]["trusted"] is True
    assert report[0]["bottom_line"] is True
    assert len(result.pdf) > len(original)
    _assert_geometry_unchanged(expected_geometry, _geometry(result.pdf))
    return result.pdf


def _rotated_pdf() -> bytes:
    reader = PdfReader(BytesIO(_text_pdf("Gedrehte Seite")))
    writer = PdfWriter()
    writer.append_pages_from_reader(reader)
    writer.pages[0].rotate(90)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _mixed_page_size_pdf() -> bytes:
    pdf = FPDF(unit="pt")
    pdf.set_font("helvetica", size=12)
    pdf.add_page(format="A4")
    pdf.cell(0, 18, "A4-Hochformat")
    pdf.add_page(format=(420.94, 595.28), orientation="L")
    pdf.cell(0, 18, "A5-Querformat")
    pdf.add_page(format="Letter")
    pdf.cell(0, 18, "Letter-Hochformat")
    return _output(pdf)


def _scan_like_pdf() -> bytes:
    scan = Image.new("RGB", (1240, 1754), "white")
    drawing = ImageDraw.Draw(scan)
    drawing.rectangle((80, 70, 1160, 1680), outline="black", width=5)
    drawing.rectangle((130, 150, 620, 230), fill=(210, 210, 210))
    for row in range(14):
        y = 320 + row * 75
        drawing.rectangle((140, y, 1080 - (row % 3) * 100, y + 15), fill="black")
    drawing.line((650, 1510, 1080, 1510), fill="black", width=4)

    png = BytesIO()
    scan.save(png, format="PNG")
    png.seek(0)

    pdf = FPDF(unit="pt", format="A4")
    pdf.add_page()
    pdf.image(png, x=0, y=0, w=pdf.w, h=pdf.h)
    return _output(pdf)


def _page_image_hashes(pdf_bytes: bytes, page: int = 0) -> set[str]:
    resources = PdfReader(BytesIO(pdf_bytes)).pages[page]["/Resources"].get_object()
    xobjects = resources.get("/XObject")
    if xobjects is None:
        return set()
    return {
        hashlib.sha256(xobject.get_object().get_data()).hexdigest()
        for xobject in xobjects.get_object().values()
        if xobject.get_object().get("/Subtype") == "/Image"
    }


def _acroform_pdf() -> bytes:
    reader = PdfReader(BytesIO(_text_pdf("Formular mit bestehendem Aktenzeichen")))
    writer = PdfWriter()
    writer.append_pages_from_reader(reader)
    field = writer.add_annotation(
        0,
        {
            "/Type": "/Annot",
            "/Subtype": "/Widget",
            "/FT": "/Tx",
            "/T": "Aktenzeichen",
            "/V": "DE-2026-001",
            "/Rect": [72, 690, 300, 720],
            "/F": 4,
            "/Ff": 0,
        },
    )
    acro_form = DictionaryObject(
        {
            NameObject("/Fields"): ArrayObject([field.indirect_reference]),
            NameObject("/NeedAppearances"): BooleanObject(True),
            NameObject("/DA"): TextStringObject("/Helv 10 Tf 0 g"),
        }
    )
    writer._root_object[NameObject("/AcroForm")] = writer._add_object(acro_form)

    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _german_metadata_pdf() -> bytes:
    pdf = FPDF(unit="pt", format="A4")
    pdf.set_title("Prüfvertrag für Gebäudeübergabe")
    pdf.set_author("[TESTPERSON]")
    pdf.set_subject("Änderungen, Fristen und Gewährleistung")
    pdf.set_keywords("Übergabe, Größe, Straße")
    pdf.add_page()
    pdf.set_font("helvetica", size=12)
    pdf.multi_cell(
        0,
        18,
        "Prüfvertrag über die Gebäudeübergabe gemäß § 1. "
        "Die Größe der Übergabefläche beträgt zwölf Quadratmeter.",
    )
    return _output(pdf)


def _large_multipage_pdf(page_count: int = 32) -> bytes:
    pdf = FPDF(unit="pt", format="A4")
    pdf.set_compression(False)
    pdf.set_font("helvetica", size=9)
    for page_number in range(1, page_count + 1):
        pdf.add_page()
        pdf.cell(0, 14, f"Anlage {page_number:02d} - technischer Belastungstest", new_x="LMARGIN")
        for line_number in range(1, 31):
            pdf.cell(
                0,
                13,
                (
                    f"Seite {page_number:02d}, Zeile {line_number:02d}: "
                    "synthetischer deutscher Dokumentinhalt für Filestead Sign."
                ),
                new_x="LMARGIN",
                new_y="NEXT",
            )
    return _output(pdf)


def _pdfa_2b_pdf() -> bytes:
    font_candidates = (
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
    )
    font_path = next((path for path in font_candidates if path.is_file()), None)
    if font_path is None:
        pytest.skip("PDF/A fixture needs an installed embeddable TrueType font")

    pdf = FPDF(
        unit="pt",
        format="A4",
        enforce_compliance=DocumentCompliance.PDFA_2B,
    )
    pdf.add_page()
    pdf.add_font("CorpusEmbedded", fname=font_path)
    pdf.set_font("CorpusEmbedded", size=12)
    pdf.cell(0, 18, "Synthetische Prüfung eines PDF/A-2b-Dokuments")
    return _output(pdf)


def _encrypted_pdf() -> bytes:
    writer = PdfWriter()
    writer.append_pages_from_reader(PdfReader(BytesIO(_text_pdf("Verschlüsseltes Dokument"))))
    writer.encrypt(user_password="[TESTPASSWORT]")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_rotated_page_signs_and_preserves_rotation(signing_material):
    original = _rotated_pdf()
    assert _geometry(original)[0][2] == 90
    signed = _sign_and_assert_valid(
        original,
        signing_material,
        field_name="FilesteadSign_rotated_page",
    )
    assert _geometry(signed)[0][2] == 90


def test_landscape_page_signs_and_preserves_media_box(signing_material):
    original = _text_pdf("Vertrag im Querformat", orientation="L")
    width, height, rotation = _geometry(original)[0]
    assert width > height
    assert rotation == 0
    signed = _sign_and_assert_valid(
        original,
        signing_material,
        field_name="FilesteadSign_landscape",
    )
    signed_width, signed_height, _ = _geometry(signed)[0]
    assert signed_width > signed_height


def test_mixed_page_sizes_sign_and_remain_distinct(signing_material):
    original = _mixed_page_size_pdf()
    original_geometry = _geometry(original)
    assert len(original_geometry) == 3
    assert len({(round(width), round(height)) for width, height, _ in original_geometry}) == 3
    signed = _sign_and_assert_valid(
        original,
        signing_material,
        field_name="FilesteadSign_mixed_sizes",
        page=1,
    )
    assert len(PdfReader(BytesIO(signed)).pages) == 3


def test_image_only_scan_like_page_signs_without_adding_text_layer(signing_material):
    original = _scan_like_pdf()
    original_reader = PdfReader(BytesIO(original))
    assert not (original_reader.pages[0].extract_text() or "").strip()
    original_images = _page_image_hashes(original)
    assert len(original_images) == 1

    signed = _sign_and_assert_valid(
        original,
        signing_material,
        field_name="FilesteadSign_image_only",
    )
    signed_reader = PdfReader(BytesIO(signed))
    assert not (signed_reader.pages[0].extract_text() or "").strip()
    assert original_images <= _page_image_hashes(signed)
    assert not (signed_reader.pages[0].extract_text() or "").strip()


def test_existing_acroform_field_survives_signing(signing_material):
    original = _acroform_pdf()
    original_fields = PdfReader(BytesIO(original)).get_fields()
    assert original_fields is not None
    assert original_fields["Aktenzeichen"]["/V"] == "DE-2026-001"

    signed = _sign_and_assert_valid(
        original,
        signing_material,
        field_name="FilesteadSign_existing_form",
    )
    signed_fields = PdfReader(BytesIO(signed)).get_fields()
    assert signed_fields is not None
    assert signed_fields["Aktenzeichen"]["/FT"] == "/Tx"
    assert signed_fields["Aktenzeichen"]["/V"] == "DE-2026-001"
    assert "FilesteadSign_existing_form" in signed_fields


def test_german_metadata_and_umlauts_survive_signing(signing_material):
    original = _german_metadata_pdf()
    original_reader = PdfReader(BytesIO(original))
    original_text = original_reader.pages[0].extract_text()
    assert "Prüfvertrag über die Gebäudeübergabe" in original_text
    assert "Größe" in original_text

    signed = _sign_and_assert_valid(
        original,
        signing_material,
        field_name="FilesteadSign_german_metadata",
    )
    signed_reader = PdfReader(BytesIO(signed))
    assert signed_reader.metadata is not None
    assert signed_reader.metadata.title == "Prüfvertrag für Gebäudeübergabe"
    assert signed_reader.metadata.author == "[TESTPERSON]"
    assert signed_reader.metadata.subject == "Änderungen, Fristen und Gewährleistung"
    assert signed_reader.metadata.get("/Keywords") == "Übergabe, Größe, Straße"
    signed_text = " ".join(signed_reader.pages[0].extract_text().split())
    assert "zwölf Quadratmeter" in signed_text


def test_large_multipage_document_signs_and_preserves_all_pages(signing_material):
    original = _large_multipage_pdf()
    assert len(original) > 75_000
    assert len(PdfReader(BytesIO(original)).pages) == 32

    signed = _sign_and_assert_valid(
        original,
        signing_material,
        field_name="FilesteadSign_large_document",
        page=31,
    )
    signed_reader = PdfReader(BytesIO(signed))
    assert len(signed_reader.pages) == 32
    assert "Anlage 32" in signed_reader.pages[-1].extract_text()


def test_pdfa_2b_identification_survives_signing(signing_material):
    original = _pdfa_2b_pdf()
    original_xmp = PdfReader(BytesIO(original)).xmp_metadata
    assert original_xmp is not None
    assert original_xmp.pdfaid_part == "2"
    assert original_xmp.pdfaid_conformance == "B"

    signed = _sign_and_assert_valid(
        original,
        signing_material,
        field_name="FilesteadSign_pdfa_2b",
    )
    signed_xmp = PdfReader(BytesIO(signed)).xmp_metadata
    assert signed_xmp is not None
    assert signed_xmp.pdfaid_part == "2"
    assert signed_xmp.pdfaid_conformance == "B"
    signature_widget = PdfReader(BytesIO(signed)).pages[0]["/Annots"][0].get_object()
    appearance_resources = signature_widget["/AP"]["/N"].get_object()["/Resources"]
    assert "/Font" not in appearance_resources


@pytest.mark.parametrize(
    ("filename", "payload"),
    (
        ("encrypted.pdf", _encrypted_pdf()),
        ("truncated.pdf", _text_pdf("Beschädigtes Dokument")[:250]),
    ),
)
def test_unsupported_pdf_profiles_are_rejected_before_storage(
    api,
    filename: str,
    payload: bytes,
):
    envelope = api.client.post(
        "/api/v1/envelopes",
        json={"title": "Negativer PDF-Kompatibilitätstest"},
    ).json()

    response = api.client.post(
        f"/api/v1/envelopes/{envelope['id']}/documents",
        files={"file": (filename, payload, "application/pdf")},
    )

    assert response.status_code == 415
    assert api.files == {}
