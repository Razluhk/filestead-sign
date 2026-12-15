"""Where a stamp actually lands on a page carrying /Rotate.

The existing rotation test only proves that signing preserves the /Rotate
entry. It says nothing about placement, which is the part the signer sees.

The editor places fields by clicking the RENDERED page, and both pdf.js and
PDFium apply /Rotate when rendering: a rotated A4 renders 842x596, not
595x842. The backend stores those coordinates as-is and stamps into
unrotated user space, so on any page with /Rotate != 0 the stamp lands
somewhere else entirely.

Rotation 0 passes and guards the working case. The other three are marked
xfail(strict=True), so they turn into ordinary passing tests the moment the
coordinate transform is implemented, and fail loudly if someone believes the
bug is fixed when it is not.

Which edges are measured changed when the signature block landed. The stamp
used to carry a pyHanko border rectangle, so the visible bounding box WAS
the field box.
The signature block draws no border; the edges it does pin down exactly are
the hairline, which spans the full field width, and the meta line sitting on
the bottom edge. Ink at the top is where the handwriting happens to start,
which depends on the name, so the top is no longer asserted - left, right
and bottom are, which is one edge more than before.
"""

from __future__ import annotations

from io import BytesIO

import pypdfium2 as pdfium
import pytest
from fpdf import FPDF
from PIL import Image
from pypdf import PdfReader, PdfWriter

from filestead_sign.core import ca
from filestead_sign.core.signing import FieldBox, sign_for_signer

# The field as the signer placed it: near the top-left of what they see.
FIELD = FieldBox(page=0, x=60.0, y=700.0, w=180.0, h=60.0, kind="signature")
INK_THRESHOLD = 40
PLACEMENT_TOLERANCE = 3


@pytest.fixture(scope="module")
def signing_material(tmp_path_factory):
    ca_dir = tmp_path_factory.mktemp("rotated-placement-ca")
    p12_path, passphrase = ca.ensure_signing_material(ca_dir)
    return p12_path, passphrase


def _a4(rotation: int) -> bytes:
    pdf = FPDF(unit="pt", format="A4")
    pdf.add_page()
    pdf.set_font("helvetica", size=12)
    pdf.cell(0, 18, "Seite mit Drehung")
    reader = PdfReader(BytesIO(bytes(pdf.output())))
    writer = PdfWriter()
    page = reader.pages[0]
    if rotation:
        page.rotation = rotation
    writer.add_page(page)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def _render(pdf_bytes: bytes) -> Image.Image:
    """Render the way a viewer does, with /Rotate and form widgets applied."""
    with pdfium.PdfDocument(pdf_bytes) as document:
        document.init_forms()
        bitmap = document[0].render(scale=1, may_draw_forms=True)
        try:
            return bitmap.to_pil().convert("L").copy()
        finally:
            bitmap.close()


def _ink_box(before: Image.Image, after: Image.Image) -> tuple[int, int, int, int] | None:
    """Bounding box, in rendered top-left pixels, of what the signing pass drew."""
    assert before.size == after.size
    width, height = before.size
    xs: list[int] = []
    ys: list[int] = []
    for y in range(height):
        for x in range(width):
            if abs(before.getpixel((x, y)) - after.getpixel((x, y))) > INK_THRESHOLD:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def _sign(pdf_bytes: bytes, signing_material) -> bytes:
    p12_path, passphrase = signing_material
    return sign_for_signer(
        pdf_bytes,
        [FIELD],
        signer_name="Test Unterzeichner",
        field_name="FilesteadSign_rotation",
        p12_path=p12_path,
        passphrase=passphrase,
        typed_text="Test Unterzeichner",
    ).pdf


def _assert_lands_where_the_signer_placed_it(rotation: int, signing_material) -> None:
    original = _a4(rotation)
    before = _render(original)
    after = _render(_sign(original, signing_material))

    box = _ink_box(before, after)
    assert box is not None, "signing drew nothing visible on the rendered page"
    left, top, right, bottom = box
    page_height = after.size[1]

    # The signer clicked on the rendered page, so the stored bottom-left y is
    # relative to that page, not to the unrotated mediabox.
    expected_left = FIELD.x
    expected_right = FIELD.x + FIELD.w
    expected_bottom = page_height - FIELD.y

    assert abs(left - expected_left) <= PLACEMENT_TOLERANCE, (
        f"/Rotate {rotation}: stamp {left}px from the left, expected {expected_left}"
    )
    assert abs(right - expected_right) <= PLACEMENT_TOLERANCE, (
        f"/Rotate {rotation}: stamp ends {right}px from the left, expected {expected_right}"
    )
    assert abs(bottom - expected_bottom) <= PLACEMENT_TOLERANCE, (
        f"/Rotate {rotation}: stamp bottom at {bottom}px, expected {expected_bottom}"
    )
    # A 180x60 field must not come out 60x180: that means it rotated with the page.
    assert (right - left) > (bottom - top), (
        f"/Rotate {rotation}: stamp is {right - left}x{bottom - top}, expected landscape"
    )


def test_stamp_lands_where_placed_on_an_unrotated_page(signing_material):
    _assert_lands_where_the_signer_placed_it(0, signing_material)


@pytest.mark.parametrize("rotation", [90, 180, 270])
@pytest.mark.xfail(
    strict=True,
    reason=(
        "known defect: stored coordinates are relative to the rendered page, "
        "but stamping uses unrotated user space and ignores /Rotate"
    ),
)
def test_stamp_lands_where_placed_on_a_rotated_page(rotation, signing_material):
    _assert_lands_where_the_signer_placed_it(rotation, signing_material)
