"""PDF stamping and PAdES signing (decision D3).

One signer pass = ONE incremental update: every visual stamp for the
signer's fields plus exactly one cryptographic PAdES signature in the
signer's first signature field. Earlier revisions stay untouched, so
previous signatures remain valid.

Coordinates arrive in PDF points, origin bottom-left, 0-based pages -
exactly what the DB stores (see filestead_sign/db/fields.py).
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import os
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image
from pyhanko import stamp
from pyhanko.keys import load_cert_from_pemder
from pyhanko.pdf_utils import images
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.pdf_utils import layout
from pyhanko.pdf_utils.layout import BoxConstraints
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign import fields, signers
from pyhanko.sign.validation import validate_pdf_signature
from pyhanko_certvalidator import ValidationContext

from filestead_sign.core import signature_render

# The raster caps belong to this module's contract with the PDF (how many
# pixels a single field may embed), so they keep their names here even though
# the drawing itself moved to signature_render.
MAX_TEXT_STAMP_PIXELS = signature_render.MAX_STAMP_PIXELS
MAX_TEXT_STAMP_SIDE = signature_render.MAX_STAMP_SIDE


logger = logging.getLogger(__name__)

# A `date` field is what the signer would have written on the "Ort, Datum"
# line, so it shows a date the way that line is filled in by hand, in the
# zone the signer lives in. The server runs on UTC: taken from there, anyone
# signing after 22:00 German time would get the previous day's date onto a
# contract, and the date on a contract is not decoration.
#
# The signer's own browser reports its zone with the signing request; this
# setting is the fallback for when it does not (an older client, a request
# made outside the UI) and the default for operators outside Germany. Either
# way it only affects what is printed in a date field. The evidence - the
# PAdES signing time, signature.signed_at, the completion proof - stays in
# UTC and is unaffected.
DISPLAY_TIMEZONE = os.environ.get("FILESTEAD_SIGN_DISPLAY_TIMEZONE", "Europe/Berlin")


def _resolve_zone(name: str | None) -> datetime.tzinfo | None:
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("timezone %r is unavailable", name)
        return None


def _display_zone(preferred: str | None = None) -> datetime.tzinfo:
    """The signer's zone, else the configured one, else UTC.

    Every step falls back rather than raising: neither a browser reporting a
    zone this platform does not know, nor a missing timezone database, may
    abort a signing pass over a printed date.
    """
    return _resolve_zone(preferred) or _resolve_zone(DISPLAY_TIMEZONE) or datetime.timezone.utc


def _field_date_text(
    moment: datetime.datetime | None = None, timezone_name: str | None = None
) -> str:
    """The date a `date` field carries, written the German way."""
    now = moment or datetime.datetime.now(datetime.timezone.utc)
    return now.astimezone(_display_zone(timezone_name)).strftime("%d.%m.%Y")


def _text_image(text: str, width: float, height: float) -> bytes:
    """Informational field raster (date, free text, checkbox)."""
    return signature_render.render_text_stamp(text, width, height)


@dataclass
class FieldBox:
    page: int
    x: float
    y: float
    w: float
    h: float
    kind: str  # signature | initials | date | text | checkbox


@dataclass
class SignResult:
    pdf: bytes
    cert_fingerprint: str
    signature_field_name: str


# pyHanko's default background layout centres the content inside a uniform
# 5-unit margin. Shrink-to-fit then scales by the tighter axis, so a 200x64
# field rendered only 169x54 of actual stamp: the box the signer dragged was
# never filled, and the proportions they saw in the editor were not the ones
# they got. Our raster already carries its own padding and matches the field
# aspect exactly, so it goes in edge to edge.
FULL_BLEED = layout.SimpleBoxLayoutRule(
    x_align=layout.AxisAlignment.ALIGN_MID,
    y_align=layout.AxisAlignment.ALIGN_MID,
    margins=layout.Margins.uniform(0),
)


def _as_stamp_style(rendered: bytes, *, border_width: int = 0) -> stamp.StaticStampStyle:
    return stamp.StaticStampStyle(
        border_width=border_width,
        background=images.PdfImage(Image.open(BytesIO(rendered))),
        background_layout=FULL_BLEED,
        background_opacity=1.0,
    )


def _field_appearance(
    text: str,
    field: FieldBox,
    *,
    image_png: bytes | None = None,
    border_width: int = 0,
) -> stamp.StaticStampStyle:
    """Appearance for an informational field (date, free text, checkbox)."""
    rendered = image_png or _text_image(text, field.w, field.h)
    return _as_stamp_style(rendered, border_width=border_width)


# Marks the block as an electronic signature. Deliberately without a date:
# a German signature block dates itself in a "Ort, Datum" line or a date
# field, not under the name. The signing time stays in the PAdES signature,
# the completion proof and the evidence row.
SIGNATURE_CAPTION = "Elektronisch signiert"


def _signature_appearance(
    field: FieldBox,
    name: str,
    *,
    style: str | None,
    image_png: bytes | None,
    caption: str | None,
) -> stamp.StaticStampStyle:
    """Appearance for a signature or initials field.

    No border: the block draws its own hairline above the caption, and a
    full rectangle on top of that turns the signature into a form box.
    """
    return _as_stamp_style(
        signature_render.render_signature_block(
            width=field.w,
            height=field.h,
            name=name,
            style=style,
            image_png=image_png,
            caption=caption,
        )
    )


def sign_for_signer(
    pdf_bytes: bytes,
    signer_fields: list[FieldBox],
    signer_name: str,
    field_name: str,
    p12_path: Path,
    passphrase: bytes,
    image_png: bytes | None = None,
    typed_text: str | None = None,
    typed_style: str | None = None,
    timezone_name: str | None = None,
    reason: str = "Signed with Filestead Sign",
) -> SignResult:
    """Stamp all of the signer's fields and apply one PAdES signature.

    The first `signature` field carries the cryptographic signature with
    the visual appearance (drawn/uploaded image or typed text). All other
    fields (date, text, additional signature fields) become plain visual
    stamps inside the SAME incremental revision, so the signature covers
    them.

    `typed_style` picks the handwriting face for a typed signature; it is
    ignored when `image_png` supplies the ink. `timezone_name` is the IANA
    zone the signer's browser reported and decides only which day a `date`
    field prints.
    """
    sig_fields = [f for f in signer_fields if f.kind == "signature"]
    if not sig_fields:
        raise ValueError("signer has no signature field")
    crypto_field = sig_fields[0]
    stamp_only = [f for f in signer_fields if f is not crypto_field]

    date_text = _field_date_text(timezone_name=timezone_name)
    display_name = (typed_text or signer_name).strip() or signer_name

    w = IncrementalPdfFileWriter(BytesIO(pdf_bytes))

    for f in stamp_only:
        if f.kind == "signature":
            # A second signature field is the same act, so it gets the same
            # block, caption included.
            style = _signature_appearance(
                f,
                display_name,
                style=typed_style,
                image_png=image_png,
                caption=SIGNATURE_CAPTION,
            )
        elif f.kind == "initials":
            # Initials are a signature too, so they are written by hand - but
            # a four-character mark has no room for a caption.
            initials = (
                "".join(part[0].upper() for part in display_name.split() if part)[:4]
                or display_name[:2].upper()
            )
            style = _signature_appearance(
                f, initials, style=typed_style, image_png=None, caption=None
            )
        else:
            if f.kind == "date":
                text = date_text
            elif f.kind == "checkbox":
                text = "X"
            else:  # text
                text = display_name
            style = _field_appearance(text, f)
        ts = stamp.StaticContentStamp(
            writer=w, style=style, box=BoxConstraints(width=f.w, height=f.h)
        )
        # round, not int: truncation pulled every stamp up to a point down and
        # left of where it was placed, against this module's own contract that
        # coordinates arrive in PDF points.
        ts.apply(f.page, round(f.x), round(f.y))

    fields.append_signature_field(
        w,
        fields.SigFieldSpec(
            sig_field_name=field_name,
            on_page=crypto_field.page,
            box=(
                crypto_field.x,
                crypto_field.y,
                crypto_field.x + crypto_field.w,
                crypto_field.y + crypto_field.h,
            ),
        ),
    )
    signer = signers.SimpleSigner.load_pkcs12(str(p12_path), passphrase=passphrase)
    appearance = _signature_appearance(
        crypto_field,
        display_name,
        style=typed_style,
        image_png=image_png,
        caption=SIGNATURE_CAPTION,
    )
    pdf_signer = signers.PdfSigner(
        signers.PdfSignatureMetadata(
            field_name=field_name,
            reason=reason,
            location="Filestead Sign",
            subfilter=fields.SigSeedSubFilter.PADES,
        ),
        signer=signer,
        stamp_style=appearance,
    )
    out = pdf_signer.sign_pdf(w).getvalue()

    cert_der = signer.signing_cert.dump()
    fingerprint = hashlib.sha256(cert_der).hexdigest()
    return SignResult(pdf=out, cert_fingerprint=fingerprint, signature_field_name=field_name)


def validate_document(pdf_bytes: bytes, ca_pem_path: Path) -> list[dict[str, Any]]:
    """Validate every embedded signature against the app CA."""
    ca_cert = load_cert_from_pemder(str(ca_pem_path))
    vc = ValidationContext(trust_roots=[ca_cert], allow_fetching=False)
    reader = PdfFileReader(BytesIO(pdf_bytes))
    report = []
    for sig in reader.embedded_signatures:
        status = validate_pdf_signature(sig, vc)
        report.append(
            {
                "field": sig.field_name,
                "intact": status.intact,
                "valid": status.valid,
                "trusted": status.trusted,
                "bottom_line": bool(status.bottom_line),
            }
        )
    return report
