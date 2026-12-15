"""Visual and OCR preservation tests using the bundled PDFium renderer.

All documents and identities in this module are synthetic. Rendering happens
in-process at a fixed resolution, without system binaries or network access.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from io import BytesIO

import pypdfium2 as pdfium
import pytest
from fpdf import FPDF
from fpdf.enums import TextMode
from PIL import Image, ImageChops, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter

from filestead_sign.core import ca
from filestead_sign.core.signing import FieldBox, sign_for_signer, validate_document

RENDER_SCALE = 2
OCR_TEXT = (
    "Prüfprotokoll zur Gebäudeübergabe",
    "Die Räume wurden vollständig geprüft.",
    "Festgestellte Mängel: beschädigte Tür und undichtes Fenster.",
    "Übergabeort: Musterstadt, Datum: 29. Juli 2026.",
)


@dataclass(frozen=True)
class PixelDifference:
    changed_pixels: int
    maximum_channel_delta: int


@pytest.fixture(scope="module")
def signing_material(tmp_path_factory):
    ca_dir = tmp_path_factory.mktemp("visual-ocr-ca")
    p12_path, passphrase = ca.ensure_signing_material(ca_dir)
    return ca_dir, p12_path, passphrase


def _output(pdf: FPDF) -> bytes:
    return bytes(pdf.output())


def _german_text_pdf(*, orientation: str) -> bytes:
    pdf = FPDF(unit="pt", format="A4", orientation=orientation)
    pdf.add_page()
    pdf.set_font("helvetica", style="B", size=17)
    pdf.cell(0, 24, "Synthetischer deutscher Übergabevertrag")
    pdf.ln(34)
    pdf.set_font("helvetica", size=11)
    pdf.multi_cell(
        0,
        17,
        (
            "Zwischen [TESTPARTEI A] und [TESTPARTEI B] wird die Übergabe "
            "eines vollständig synthetischen Prüfobjekts vereinbart. "
            "Änderungen, Mängel und Fristen werden ausschließlich zu "
            "Kompatibilitätszwecken aufgeführt."
        ),
    )
    pdf.ln(12)
    pdf.cell(0, 17, "Referenz: DE-TEST-2026-071")
    return _output(pdf)


def _rotated_german_text_pdf() -> bytes:
    reader = PdfReader(BytesIO(_german_text_pdf(orientation="P")))
    writer = PdfWriter()
    writer.append_pages_from_reader(reader)
    writer.pages[0].rotate(90)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _render_page(pdf_bytes: bytes, page_number: int = 0) -> Image.Image:
    with pdfium.PdfDocument(pdf_bytes) as document:
        document.init_forms()
        page = document[page_number]
        bitmap = page.render(scale=RENDER_SCALE, may_draw_forms=True)
        try:
            return bitmap.to_pil().convert("RGB").copy()
        finally:
            bitmap.close()


def _raw_page_geometry(pdf_bytes: bytes, page_number: int = 0) -> tuple[float, float, int]:
    page = PdfReader(BytesIO(pdf_bytes)).pages[page_number]
    return (
        float(page.mediabox.width),
        float(page.mediabox.height),
        int(page.get("/Rotate", 0)) % 360,
    )


def _field_mask_box(
    field: FieldBox,
    *,
    raw_width: float,
    raw_height: float,
    rotation: int,
    rendered_size: tuple[int, int],
) -> tuple[int, int, int, int]:
    """Map the exact PDF field rectangle to PDFium's top-left pixel space."""
    x0, y0 = field.x, field.y
    x1, y1 = field.x + field.w, field.y + field.h
    if rotation == 0:
        left, top, right, bottom = x0, raw_height - y1, x1, raw_height - y0
    elif rotation == 90:
        left, top, right, bottom = y0, x0, y1, x1
    elif rotation == 180:
        left, top, right, bottom = (
            raw_width - x1,
            y0,
            raw_width - x0,
            y1,
        )
    elif rotation == 270:
        left, top, right, bottom = (
            raw_height - y1,
            raw_width - x1,
            raw_height - y0,
            raw_width - x0,
        )
    else:
        raise AssertionError(f"Unsupported page rotation: {rotation}")
    if rotation in {0, 180}:
        rendered_width, rendered_height = raw_width, raw_height
    else:
        rendered_width, rendered_height = raw_height, raw_width
    scale_x = rendered_size[0] / rendered_width
    scale_y = rendered_size[1] / rendered_height
    return (
        math.floor(left * scale_x),
        math.floor(top * scale_y),
        math.ceil(right * scale_x),
        math.ceil(bottom * scale_y),
    )


def _pixel_difference(
    before: Image.Image,
    after: Image.Image,
    *,
    ignored_box: tuple[int, int, int, int] | None = None,
) -> PixelDifference:
    assert before.size == after.size
    difference = ImageChops.difference(before, after)
    channels = difference.split()
    magnitude = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
    if ignored_box is not None:
        magnitude.paste(0, ignored_box)
    histogram = magnitude.histogram()
    changed_pixels = sum(histogram[1:])
    maximum_delta = max((value for value, count in enumerate(histogram) if count), default=0)
    return PixelDifference(changed_pixels, maximum_delta)


def _sign(
    original: bytes,
    field: FieldBox,
    signing_material,
    *,
    field_name: str,
) -> bytes:
    ca_dir, p12_path, passphrase = signing_material
    result = sign_for_signer(
        original,
        [field],
        signer_name="[TESTPERSON]",
        field_name=field_name,
        p12_path=p12_path,
        passphrase=passphrase,
        typed_text="[TESTPERSON]",
    )
    report = validate_document(result.pdf, ca_dir / "ca.pem")
    assert len(report) == 1
    assert report[0]["field"] == field_name
    assert report[0]["bottom_line"] is True
    return result.pdf


def _assert_visual_change_is_confined_to_field(
    original: bytes,
    signed: bytes,
    field: FieldBox,
) -> tuple[PixelDifference, tuple[int, int, int, int]]:
    before = _render_page(original, field.page)
    after = _render_page(signed, field.page)
    raw_width, raw_height, rotation = _raw_page_geometry(original, field.page)
    mask_box = _field_mask_box(
        field,
        raw_width=raw_width,
        raw_height=raw_height,
        rotation=rotation,
        rendered_size=before.size,
    )

    inside = _pixel_difference(
        before.crop(mask_box),
        after.crop(mask_box),
    )
    outside = _pixel_difference(before, after, ignored_box=mask_box)
    field_pixels = (mask_box[2] - mask_box[0]) * (mask_box[3] - mask_box[1])

    assert inside.changed_pixels > 500
    assert inside.changed_pixels < field_pixels * 0.5
    assert outside.changed_pixels == 0
    assert outside.maximum_channel_delta == 0
    return inside, mask_box


@pytest.mark.parametrize(
    ("profile", "original", "field", "expected_size"),
    (
        pytest.param(
            "landscape",
            _german_text_pdf(orientation="L"),
            FieldBox(page=0, x=590, y=48, w=180, h=62, kind="signature"),
            (1684, 1191),
            id="landscape",
        ),
        pytest.param(
            "rotated_90",
            _rotated_german_text_pdf(),
            FieldBox(page=0, x=72, y=48, w=180, h=62, kind="signature"),
            (1684, 1191),
            id="rotated-90",
        ),
    ),
)
def test_pdfium_rendering_changes_only_inside_signature_rectangle(
    signing_material,
    profile: str,
    original: bytes,
    field: FieldBox,
    expected_size: tuple[int, int],
):
    before = _render_page(original)
    assert before.size == expected_size

    signed = _sign(
        original,
        field,
        signing_material,
        field_name=f"FilesteadSign_visual_{profile}",
    )
    _assert_visual_change_is_confined_to_field(original, signed, field)


def _scan_image() -> bytes:
    image = Image.new("RGB", (1240, 1754), (241, 238, 228))
    drawing = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    drawing.rectangle((55, 45, 1185, 1709), outline=(52, 49, 45), width=4)
    drawing.text(
        (110, 105),
        "PRÜFPROTOKOLL - GEBÄUDEÜBERGABE",
        fill=(24, 24, 24),
        font=font,
    )
    drawing.text((110, 175), "Referenz: DE-TEST-OCR-2026", fill=(50, 50, 50), font=font)
    for row in range(12):
        y = 300 + row * 82
        right = 1090 - (row % 4) * 85
        drawing.line((115, y, right, y), fill=(70, 68, 62), width=5)
        drawing.line((115, y + 21, right - 70, y + 21), fill=(135, 130, 118), width=3)
    drawing.rectangle((105, 1430, 1135, 1580), outline=(80, 76, 70), width=3)
    drawing.text((125, 1460), "Unterschrift nach Prüfung", fill=(55, 52, 48), font=font)

    output = BytesIO()
    image.save(output, format="PNG", optimize=False)
    return output.getvalue()


def _scan_like_pdf(*, include_ocr: bool) -> bytes:
    scan_png = BytesIO(_scan_image())
    pdf = FPDF(unit="pt", format="A4")
    pdf.add_page()
    pdf.image(scan_png, x=0, y=0, w=pdf.w, h=pdf.h)
    if include_ocr:
        pdf.set_font("helvetica", size=9)
        pdf.text_mode = TextMode.INVISIBLE
        for line_number, text in enumerate(OCR_TEXT):
            pdf.text(x=54, y=90 + line_number * 24, text=text)
        pdf.text_mode = TextMode.FILL
    return _output(pdf)


def _normalized_pypdf_text(pdf_bytes: bytes) -> str:
    text = PdfReader(BytesIO(pdf_bytes)).pages[0].extract_text()
    return " ".join((text or "").split())


def _normalized_pdfium_text(pdf_bytes: bytes) -> str:
    with pdfium.PdfDocument(pdf_bytes) as document:
        page = document[0]
        text_page = page.get_textpage()
        try:
            return " ".join(text_page.get_text_range().split())
        finally:
            text_page.close()


def _page_image_hashes(pdf_bytes: bytes) -> set[str]:
    resources = PdfReader(BytesIO(pdf_bytes)).pages[0]["/Resources"].get_object()
    xobjects = resources.get("/XObject")
    if xobjects is None:
        return set()
    return {
        hashlib.sha256(xobject.get_object().get_data()).hexdigest()
        for xobject in xobjects.get_object().values()
        if xobject.get_object().get("/Subtype") == "/Image"
    }


def test_searchable_scan_preserves_ocr_image_stream_and_rendering(signing_material):
    image_only = _scan_like_pdf(include_ocr=False)
    original = _scan_like_pdf(include_ocr=True)
    original_text = _normalized_pypdf_text(original)
    original_pdfium_text = _normalized_pdfium_text(original)
    original_images = _page_image_hashes(original)

    assert _pixel_difference(_render_page(image_only), _render_page(original)).changed_pixels == 0
    assert all(line in original_text for line in OCR_TEXT)
    assert all(line in original_pdfium_text for line in OCR_TEXT)
    assert len(original_images) == 1

    field = FieldBox(page=0, x=310, y=48, w=220, h=64, kind="signature")
    signed = _sign(
        original,
        field,
        signing_material,
        field_name="FilesteadSign_searchable_scan",
    )

    assert _normalized_pypdf_text(signed) == original_text
    assert _normalized_pdfium_text(signed) == original_pdfium_text
    assert original_images <= _page_image_hashes(signed)
    _assert_visual_change_is_confined_to_field(original, signed, field)
