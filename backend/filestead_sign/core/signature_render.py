"""Visual appearance of a stamped field.

Everything a signer sees on the page is drawn here and handed to pyHanko as
pixels. Rasterising instead of embedding a font is deliberate: a PDF/A input
must not gain a base-font reference from us (see signing.py).

Two shapes exist.

`render_signature_block` draws the signature proper: the ink (a handwritten
name or the signer's own drawn/uploaded image) sitting on a baseline, a
hairline underneath it, and one small caption marking it as an electronic
signature. The layout is the same for all three appearance modes so a
document signed by several people does not look like three different
products.

The caption carries no date. A German signature block is "Ort, Datum" beside
or above the line, never a timestamp printed under the name, and the signing
time is not lost by leaving it out: it is in the PAdES signature itself, in
the completion proof, in the evidence row, and in any date field the sender
placed.

`render_text_stamp` draws the plain informational fields (date, free text,
checkbox) and keeps the older centred, wrapped behaviour, which is right for
a data value and wrong for a name.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

FONT_DIR = Path(__file__).resolve().parent.parent / "fonts"
FONT_MANIFEST = FONT_DIR / "fonts.json"

# Same caps as before: a stamp is a decoration, not a payload. They bound
# both the memory used while drawing and the bytes embedded per field.
MAX_STAMP_PIXELS = 2_000_000
MAX_STAMP_SIDE = 2048

# Supersampling factor. The old value of 2 was fine for a grotesque at 10 pt
# but tears the thin joins of a script face apart; 4 plus a LANCZOS
# downsample is what makes the strokes read as ink.
SUPERSAMPLE = 4

# Ink, not print. Pure black reads as another line of document text; this is
# the blue-black of a fountain pen and separates the signature from the page.
# The frontend draws its pad in the same colour (style.css --cs-ink).
INK = (18, 35, 63, 255)
# The rule is embedded as pixels and ends up well under a point thick on the
# page, so it needs real opacity: at alpha 64 it simply vanished in a viewer.
RULE = (18, 35, 63, 110)
META_INK = (92, 98, 112, 255)

DEFAULT_STYLE = "caveat"

# Where the name sits inside the ink zone: descenders (g, y, ß) get the
# remainder below it, which is what makes the line read as written rather
# than as a centred label.
BASELINE_RATIO = 0.78
SIDE_PAD_RATIO = 0.045
MIN_HAND_PX = 8

# Below this the block degenerates: the meta line would be unreadable, so a
# very flat field carries ink only.
MIN_BLOCK_HEIGHT_PT = 24.0


@dataclass(frozen=True)
class HandStyle:
    key: str
    label: str
    file: str
    family: str
    weight: int


# The order is the order the signer sees. Caveat first because a ballpoint
# hand is the one that looks plausible on a contract; the calligraphic and
# the felt-tip options exist so several signers on one document do not all
# share the same handwriting.
STYLE_LABELS: dict[str, str] = {
    "caveat": "Kugelschreiber",
    "allura": "Kalligrafisch",
    "kalam": "Filzstift",
}


@lru_cache(maxsize=1)
def _manifest() -> dict[str, dict]:
    try:
        return json.loads(FONT_MANIFEST.read_text(encoding="utf-8"))
    except OSError:
        logger.error(
            "signature fonts missing at %s - typed signatures fall back to the "
            "default face. Run scripts/build_signature_fonts.py and rebuild the image.",
            FONT_DIR,
        )
        return {}


@lru_cache(maxsize=1)
def available_styles() -> tuple[HandStyle, ...]:
    """The styles this installation can actually render, in display order."""
    manifest = _manifest()
    styles = []
    for key, label in STYLE_LABELS.items():
        entry = manifest.get(key)
        if not entry or not (FONT_DIR / entry["file"]).is_file():
            continue
        styles.append(
            HandStyle(
                key=key,
                label=label,
                file=entry["file"],
                family=entry.get("family", key),
                weight=int(entry.get("weight", 400)),
            )
        )
    return tuple(styles)


def style_keys() -> tuple[str, ...]:
    return tuple(s.key for s in available_styles())


def _resolve_style(style: str | None) -> HandStyle | None:
    styles = {s.key: s for s in available_styles()}
    if not styles:
        return None
    return styles.get(style or DEFAULT_STYLE) or styles.get(DEFAULT_STYLE)


@lru_cache(maxsize=64)
def _hand_font(file_name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_DIR / file_name), size=size)


@lru_cache(maxsize=8)
def _coverage(style_key: str) -> frozenset[int]:
    entry = _manifest().get(style_key, {})
    covered: set[int] = set()
    for start, end in entry.get("coverage", []):
        covered.update(range(start, end + 1))
    return frozenset(covered)


def supports(style_key: str, text: str) -> bool:
    """Can this face draw every character of the name?

    Pillow has no font fallback: an uncovered character is drawn as .notdef,
    a hollow box, straight into a signed document. Checking beforehand lets
    us fall back to a face that can, loudly.
    """
    covered = _coverage(style_key)
    if not covered:
        return False
    return all(ord(ch) in covered or ch.isspace() for ch in text)


def _pick_font_file(style: str | None, text: str) -> tuple[str, str] | None:
    """Return (file, style_key) for the first face that can draw `text`."""
    chosen = _resolve_style(style)
    if chosen is None:
        return None
    if supports(chosen.key, text):
        return chosen.file, chosen.key
    for candidate in available_styles():
        if supports(candidate.key, text):
            logger.warning(
                "handwriting style %r cannot render all characters of the signature "
                "name; using %r instead",
                chosen.key,
                candidate.key,
            )
            return candidate.file, candidate.key
    logger.warning(
        "no handwriting face covers the signature name; falling back to the "
        "default typeface"
    )
    return None


def _canvas_size(width: float, height: float) -> tuple[int, int]:
    """Supersampled pixel size for a field box given in PDF points."""
    pixel_width = max(32, round(width * SUPERSAMPLE))
    pixel_height = max(16, round(height * SUPERSAMPLE))
    reduction = min(
        1.0,
        MAX_STAMP_SIDE / pixel_width,
        MAX_STAMP_SIDE / pixel_height,
        (MAX_STAMP_PIXELS / (pixel_width * pixel_height)) ** 0.5,
    )
    return max(32, round(pixel_width * reduction)), max(16, round(pixel_height * reduction))


def _fit_handwriting(
    drawing: ImageDraw.ImageDraw,
    text: str,
    font_file: str,
    max_width: int,
    above_baseline: int,
    below_baseline: int,
) -> tuple[ImageFont.FreeTypeFont, tuple[int, int, int, int]]:
    """Largest size at which the name fits on one line, with its bbox.

    A name never wraps - it is one gesture. Too long simply means smaller.
    The bbox is measured against the baseline (anchor "ls"), so its top is
    negative and its bottom is the descender depth.
    """

    def measure(size: int) -> tuple[int, int, int, int]:
        font = _hand_font(font_file, size)
        return drawing.textbbox((0, 0), text, font=font, anchor="ls")

    def fits(box: tuple[int, int, int, int]) -> bool:
        return (
            box[2] - box[0] <= max_width
            and -box[1] <= above_baseline
            and box[3] <= below_baseline
        )

    size = max(MIN_HAND_PX, above_baseline + below_baseline)
    box = measure(size)
    # One proportional jump gets within a few percent; the loops below only
    # correct the remainder instead of walking hundreds of sizes.
    width = max(1, box[2] - box[0])
    height = max(1, -box[1])
    scale = min(max_width / width, above_baseline / height)
    size = max(MIN_HAND_PX, min(size, int(size * scale)))
    box = measure(size)

    while size > MIN_HAND_PX and not fits(box):
        size -= 1
        box = measure(size)
    while fits(measure(size + 1)):
        size += 1
        box = measure(size)
    return _hand_font(font_file, size), box


def _draw_handwriting(
    canvas: Image.Image,
    text: str,
    font_file: str,
    zone: tuple[int, int, int, int],
) -> None:
    """Draw the name on the baseline of `zone` (left, top, right, bottom)."""
    left, top, right, bottom = zone
    drawing = ImageDraw.Draw(canvas)
    zone_height = bottom - top
    # BASELINE_RATIO only splits the budget while fitting: how much room the
    # ascenders get and how much is left for descenders to hang into.
    fit_baseline = top + round(zone_height * BASELINE_RATIO)
    max_width = right - left
    font, box = _fit_handwriting(
        drawing,
        text,
        font_file,
        max_width,
        above_baseline=max(1, fit_baseline - top),
        below_baseline=max(1, bottom - fit_baseline),
    )

    # A short name is limited by the field width, not its height, and would
    # otherwise hang at the bottom of a tall field with a hole above it. Sit
    # the measured ink optically centred in the zone instead.
    ink_height = box[3] - box[1]
    baseline = top + round((zone_height - ink_height) / 2) - box[1]
    baseline = max(top - box[1], min(baseline, bottom - box[3]))

    text_width = box[2] - box[0]
    if text_width <= max_width:
        drawing.text((left - box[0], baseline), text, font=font, fill=INK, anchor="ls")
        return

    # Still too wide at the minimum size: condense rather than truncate. A
    # signature that is missing letters is worse than one that is narrow.
    scratch = Image.new("RGBA", (text_width + 2, canvas.height), (0, 0, 0, 0))
    ImageDraw.Draw(scratch).text(
        (-box[0], baseline), text, font=font, fill=INK, anchor="ls"
    )
    condensed = scratch.resize((max_width, canvas.height), Image.LANCZOS)
    canvas.alpha_composite(condensed, (left, 0))


def _trim_to_ink(image: Image.Image) -> Image.Image:
    """Crop a drawn or uploaded signature down to its actual strokes.

    signature_pad hands us the whole pad, and a scanned signature is usually
    a small mark on a large white sheet. Stamping that unchanged shrinks the
    visible signature to a fraction of the field it was placed in. An opaque
    image is additionally lifted off its near-white background, which is what
    keeps a scan from covering the document text with a white rectangle.
    """
    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    if alpha.getextrema()[0] >= 250:
        greyscale = rgba.convert("L")
        # 246: dark enough to ignore scanner noise and JPEG-ish halos, light
        # enough to keep a pale pen stroke.
        mask = greyscale.point(lambda v: 255 if v < 246 else 0)
        rgba.putalpha(mask)
        alpha = mask
    box = alpha.getbbox()
    return rgba.crop(box) if box else rgba


def _place_image(canvas: Image.Image, image_png: bytes, zone: tuple[int, int, int, int]) -> None:
    left, top, right, bottom = zone
    with Image.open(BytesIO(image_png)) as opened:
        ink = _trim_to_ink(opened)
    zone_width = max(1, right - left)
    zone_height = max(1, bottom - top)
    scale = min(zone_width / ink.width, zone_height / ink.height)
    width = max(1, round(ink.width * scale))
    height = max(1, round(ink.height * scale))
    resized = ink.resize((width, height), Image.LANCZOS)
    canvas.alpha_composite(resized, (left, top + (zone_height - height) // 2))


def _meta_font(size: int) -> ImageFont.ImageFont:
    """Small grotesque for the meta line.

    Pillow's bundled face is used on purpose: it covers the digits, the Latin
    letters and the middle dot this line needs, and shipping a fourth font
    file for one 5 pt line would be weight without benefit.
    """
    return ImageFont.load_default(size=size)


def _fit_meta(
    drawing: ImageDraw.ImageDraw, variants: list[str], font: ImageFont.ImageFont, max_width: int
) -> str | None:
    for variant in variants:
        box = drawing.textbbox((0, 0), variant, font=font, anchor="ls")
        if box[2] - box[0] <= max_width:
            return variant
    return None


def render_signature_block(
    *,
    width: float,
    height: float,
    name: str,
    style: str | None = None,
    image_png: bytes | None = None,
    caption: str | None = None,
    app_label: str = "Filestead Sign",
) -> bytes:
    """Render one signature field: ink, hairline, caption.

    `width`/`height` are the field box in PDF points. If `image_png` is given
    it is used as the ink and `name` is ignored; otherwise the name is
    written in the requested handwriting style. `caption` set to None leaves
    the block as ink only, which is what a small initials box needs.
    """
    pixel_width, pixel_height = _canvas_size(width, height)
    canvas = Image.new("RGBA", (pixel_width, pixel_height), (0, 0, 0, 0))
    drawing = ImageDraw.Draw(canvas)

    pad = max(2, round(pixel_width * SIDE_PAD_RATIO))
    left, right = pad, pixel_width - pad
    ink_bottom = pixel_height

    with_meta = bool(caption) and height >= MIN_BLOCK_HEIGHT_PT
    if with_meta:
        # The caption keeps a fixed share of the box so the block looks the
        # same on a 60 pt field and on a 30 pt one.
        meta_size = max(6, min(round(pixel_height * 0.115), round(6.0 * SUPERSAMPLE)))
        meta_font = _meta_font(meta_size)
        gap = max(2, round(meta_size * 0.55))
        baseline = pixel_height - max(2, round(meta_size * 0.35))
        rule_y = baseline - meta_size - gap
        variants = [
            f"{caption} · {app_label}",
            f"{caption}",
            f"{app_label}",
        ]
        line = _fit_meta(drawing, variants, meta_font, right - left)
        if line is None or rule_y <= pixel_height * 0.35:
            with_meta = False
        else:
            # Edge to edge, not inset like the text: the rule is the block's
            # own baseline, and it is the one element that marks the exact
            # width of the field it was stamped into.
            drawing.line(
                [(0, rule_y), (pixel_width - 1, rule_y)],
                fill=RULE,
                width=max(2, SUPERSAMPLE),
            )
            drawing.text((left, baseline), line, font=meta_font, fill=META_INK, anchor="ls")
            ink_bottom = rule_y - gap

    zone = (left, max(1, round(pixel_height * 0.04)), right, ink_bottom)
    if image_png:
        _place_image(canvas, image_png, zone)
    else:
        text = name.strip()
        chosen = _pick_font_file(style, text) if text else None
        if chosen is None:
            _draw_default_text(canvas, text, zone)
        else:
            _draw_handwriting(canvas, text, chosen[0], zone)

    return _encode(canvas)


def _draw_default_text(canvas: Image.Image, text: str, zone: tuple[int, int, int, int]) -> None:
    """Last resort when no handwriting face can draw the name."""
    left, top, right, bottom = zone
    drawing = ImageDraw.Draw(canvas)
    size = max(8, (bottom - top) // 2)
    font = _meta_font(size)
    while size > 8:
        box = drawing.textbbox((0, 0), text, font=font, anchor="ls")
        if box[2] - box[0] <= right - left and -box[1] <= bottom - top:
            break
        size -= 1
        font = _meta_font(size)
    drawing.text((left, top + round((bottom - top) * BASELINE_RATIO)), text, font=font, fill=INK, anchor="ls")


def _encode(canvas: Image.Image) -> bytes:
    output = BytesIO()
    canvas.save(output, format="PNG", optimize=True)
    return output.getvalue()


# --------------------------------------------------------------- plain text
# Informational fields (date, free text, checkbox). Centred and wrapped: for
# a data value that is the right shape, and it is the behaviour these fields
# have had since 0.1.


def _text_width(drawing: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> int:
    bounds = drawing.textbbox((0, 0), text, font=font)
    return bounds[2] - bounds[0]


def _wrap_stamp_text(
    drawing: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        current = ""
        for character in paragraph:
            candidate = current + character
            if not current or _text_width(drawing, candidate, font) <= max_width:
                current = candidate
            else:
                lines.append(current.rstrip())
                current = character.lstrip()
        lines.append(current.rstrip())
    return lines


def _fit_stamp_text(
    drawing: ImageDraw.ImageDraw,
    text: str,
    pixel_width: int,
    pixel_height: int,
) -> tuple[str, ImageFont.ImageFont]:
    max_width = max(1, pixel_width - 12)
    max_height = max(1, pixel_height - 8)
    initial_size = max(10, min(28, pixel_height // max(2, len(text.splitlines()) + 1)))

    for font_size in range(initial_size, 7, -1):
        font = ImageFont.load_default(size=font_size)
        wrapped = "\n".join(_wrap_stamp_text(drawing, text, font, max_width))
        bounds = drawing.multiline_textbbox((0, 0), wrapped, font=font, spacing=4)
        if bounds[3] - bounds[1] <= max_height:
            return wrapped, font

    font = ImageFont.load_default(size=8)
    lines = _wrap_stamp_text(drawing, text, font, max_width)
    line_height = max(1, drawing.textbbox((0, 0), "Ag", font=font)[3] + 4)
    max_lines = max(1, max_height // line_height)
    visible = lines[:max_lines]
    if len(lines) > max_lines:
        suffix = "..."
        last = visible[-1].rstrip()
        while last and _text_width(drawing, last + suffix, font) > max_width:
            last = last[:-1]
        visible[-1] = last + suffix
    return "\n".join(visible), font


def render_text_stamp(text: str, width: float, height: float) -> bytes:
    """Render an informational field to pixels (centred, wrapped)."""
    scale = 2
    pixel_width = max(32, round(width * scale))
    pixel_height = max(16, round(height * scale))
    reduction = min(
        1.0,
        MAX_STAMP_SIDE / pixel_width,
        MAX_STAMP_SIDE / pixel_height,
        (MAX_STAMP_PIXELS / (pixel_width * pixel_height)) ** 0.5,
    )
    pixel_width = max(32, round(pixel_width * reduction))
    pixel_height = max(16, round(pixel_height * reduction))
    canvas = Image.new("RGBA", (pixel_width, pixel_height), (255, 255, 255, 0))
    drawing = ImageDraw.Draw(canvas)
    fitted_text, font = _fit_stamp_text(drawing, text, pixel_width, pixel_height)
    bounds = drawing.multiline_textbbox((0, 0), fitted_text, font=font, spacing=4)
    text_width = bounds[2] - bounds[0]
    text_height = bounds[3] - bounds[1]
    position = (
        max(6, (pixel_width - text_width) // 2),
        max(4, (pixel_height - text_height) // 2 - bounds[1]),
    )
    drawing.multiline_text(position, fitted_text, fill=INK, font=font, spacing=4)
    return _encode(canvas)
