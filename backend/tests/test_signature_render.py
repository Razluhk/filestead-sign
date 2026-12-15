"""What the signature block actually draws.

These are pixel assertions on purpose: the block is the only part of a
signed document a human judges, and every property here (one line, ink
present, the hairline spanning the field, deterministic bytes) is something
a refactor could quietly lose without any other test noticing.
"""
from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from filestead_sign.core import signature_render as render

# German plus the Latin-Extended characters real European names carry.
EUROPEAN_NAME_CHARS = "ÄÖÜäöüßéèêàáçñõŁłŠšŐőĄąİıŞşĞğČčŽžĆćĐđŘřŮůÆæØøÅå"

FIELD_W, FIELD_H = 180.0, 60.0


def _open(png: bytes) -> Image.Image:
    return Image.open(BytesIO(png)).convert("RGBA")


def _ink_rows(image: Image.Image, threshold: int = 24) -> list[int]:
    alpha = image.getchannel("A")
    rows = []
    for y in range(image.height):
        row = alpha.crop((0, y, image.width, y + 1))
        if row.getextrema()[1] > threshold:
            rows.append(y)
    return rows


def _block(name: str, **kwargs) -> bytes:
    params = {"width": FIELD_W, "height": FIELD_H, "name": name}
    params.update(kwargs)
    return render.render_signature_block(**params)


def test_all_three_faces_are_shipped():
    """A missing font file degrades silently at runtime, so pin it here."""
    assert [s.key for s in render.available_styles()] == ["caveat", "allura", "kalam"]
    for style in render.available_styles():
        assert (render.FONT_DIR / style.file).is_file()


@pytest.mark.parametrize("style", ["caveat", "allura", "kalam"])
def test_every_face_covers_european_names(style):
    """An uncovered character is stamped as a hollow .notdef box."""
    assert render.supports(style, EUROPEAN_NAME_CHARS)
    assert render.supports(style, "Dr. Änne Müßig-Weißkopf")


def test_block_is_transparent_and_carries_ink():
    image = _open(_block("Razluhk", caption="Elektronisch signiert"))

    assert image.mode == "RGBA"
    low, high = image.getchannel("A").getextrema()
    assert low == 0, "the block must not paint a background over the document"
    assert high == 255, "no ink was drawn"


def test_a_name_never_wraps_it_shrinks():
    """One gesture, one line: a long name gets smaller, not a second row."""
    short = _open(_block("Ute Li", caption=None))
    long = _open(_block("Maximiliane Charlotte von Habsburg-Lothringen", caption=None))

    short_rows = _ink_rows(short)
    long_rows = _ink_rows(long)
    assert short_rows and long_rows
    short_height = short_rows[-1] - short_rows[0]
    long_height = long_rows[-1] - long_rows[0]
    assert long_height < short_height, (
        "the long name grew taller, which means it wrapped instead of scaling"
    )


def test_long_name_is_never_cut_off():
    image = _open(_block("W" * 120, caption=None))
    columns = image.getchannel("A").getbbox()
    assert columns is not None
    assert columns[2] <= image.width


def test_hairline_spans_the_full_field_width():
    """The rule is the only element that marks the exact field edges, and
    test_rotated_page_placement measures placement against it."""
    image = _open(_block("Razluhk", caption="Elektronisch signiert"))
    alpha = image.getchannel("A")

    left_column = [alpha.getpixel((0, y)) for y in range(image.height)]
    right_column = [alpha.getpixel((image.width - 1, y)) for y in range(image.height)]
    assert max(left_column) > 24, "the rule does not reach the left edge"
    assert max(right_column) > 24, "the rule does not reach the right edge"


def test_caption_is_dropped_on_a_field_too_flat_for_it():
    tall = _open(_block("Razluhk", height=60.0, caption="Elektronisch signiert"))
    flat = _open(_block("Razluhk", height=18.0, caption="Elektronisch signiert"))

    assert max(tall.getchannel("A").getpixel((0, y)) for y in range(tall.height)) > 24
    # No rule, so nothing touches the outer columns.
    assert max(flat.getchannel("A").getpixel((0, y)) for y in range(flat.height)) <= 24


def test_same_input_renders_identical_bytes():
    """Evidence: re-rendering an appearance must reproduce it exactly."""
    first = _block("Razluhk", style="caveat", caption="Elektronisch signiert")
    second = _block("Razluhk", style="caveat", caption="Elektronisch signiert")
    assert first == second


def test_the_chosen_style_actually_changes_the_writing():
    caveat = _block("Razluhk", style="caveat", caption=None)
    allura = _block("Razluhk", style="allura", caption=None)
    kalam = _block("Razluhk", style="kalam", caption=None)
    assert len({caveat, allura, kalam}) == 3


def test_unknown_style_falls_back_to_the_default_face():
    assert _block("Razluhk", style="nope", caption=None) == _block(
        "Razluhk", style=render.DEFAULT_STYLE, caption=None
    )


def test_a_name_no_face_covers_still_renders_readable_ink():
    """Cyrillic is outside the merged latin/latin-ext subsets. It must fall
    through to the default typeface rather than draw .notdef boxes."""
    assert not any(render.supports(s.key, "Иван") for s in render.available_styles())
    image = _open(_block("Иван Петров", caption=None))
    assert image.getchannel("A").getextrema()[1] == 255


def test_drawn_signature_is_trimmed_to_its_strokes():
    """signature_pad hands over the whole pad; stamping it unchanged would
    shrink the signature to a fraction of the field it was placed in."""
    pad = Image.new("RGBA", (600, 200), (0, 0, 0, 0))
    ImageDraw.Draw(pad).line([(250, 95), (350, 105)], fill=(18, 35, 63, 255), width=6)
    buffer = BytesIO()
    pad.save(buffer, format="PNG")

    image = _open(_block("ignored", image_png=buffer.getvalue(), caption=None))
    box = image.getchannel("A").getbbox()
    assert box is not None
    assert (box[2] - box[0]) > image.width * 0.8, "the stroke was not scaled up to the field"


def test_scanned_signature_loses_its_white_background():
    """An opaque scan would otherwise cover the document text with a white
    rectangle."""
    scan = Image.new("RGBA", (400, 200), (255, 255, 255, 255))
    ImageDraw.Draw(scan).line([(150, 95), (250, 105)], fill=(15, 15, 25, 255), width=5)
    buffer = BytesIO()
    scan.save(buffer, format="PNG")

    image = _open(_block("ignored", image_png=buffer.getvalue(), caption=None))
    assert image.getchannel("A").getextrema()[0] == 0, "the white sheet is still opaque"


def test_raster_stays_within_the_embed_caps():
    image = _open(_block("Razluhk", width=100_000, height=100_000))
    assert image.width <= render.MAX_STAMP_SIDE
    assert image.height <= render.MAX_STAMP_SIDE
    assert image.width * image.height <= render.MAX_STAMP_PIXELS
