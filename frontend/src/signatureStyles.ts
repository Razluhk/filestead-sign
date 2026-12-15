// The handwriting faces a typed signature can be written in. Must stay in
// step with STYLE_LABELS in backend/filestead_sign/core/signature_render.py and
// with the font imports in main.ts: the key travels to the API as
// `typed_style`, and the backend stamps the PDF with the matching TTF.
export interface HandStyle {
  key: string
  label: string
  family: string
  weight: number
}

export const HAND_STYLES: HandStyle[] = [
  { key: 'caveat', label: 'Kugelschreiber', family: 'Caveat', weight: 600 },
  { key: 'allura', label: 'Kalligrafisch', family: 'Allura', weight: 400 },
  { key: 'kalam', label: 'Filzstift', family: 'Kalam', weight: 400 },
]

export const DEFAULT_HAND_STYLE = HAND_STYLES[0].key

// The pad draws in the same ink the stamp is rendered with, so a drawn and a
// typed signature on one document are the same colour (--cs-ink).
export const INK_COLOR = '#12233f'

export function handStyle(key: string): HandStyle {
  return HAND_STYLES.find((s) => s.key === key) ?? HAND_STYLES[0]
}

// Caption under the hairline. Must match SIGNATURE_CAPTION in
// backend/filestead_sign/core/signing.py. Carries no date on purpose: a German
// signature block dates itself in a "Ort, Datum" line or a date field, never
// under the name, and the signing time is kept by the PAdES signature, the
// completion proof and the evidence row.
export const SIGNATURE_CAPTION = 'Elektronisch signiert'

/**
 * Largest font size at which `text` fits the box, mirroring the backend:
 * a name is one line and never wraps, so too long simply means smaller.
 *
 * `measured` is the text's size at `referencePx`; passing it in keeps this
 * pure and testable without a DOM.
 */
export function fitFontSize(
  measured: { width: number; height: number },
  referencePx: number,
  boxWidth: number,
  boxHeight: number,
  fill = 0.92,
): number {
  if (!measured.width || !measured.height || boxWidth <= 0 || boxHeight <= 0) return 0
  const scale = Math.min(
    (boxWidth * fill) / measured.width,
    (boxHeight * fill) / measured.height,
  )
  return Math.max(6, referencePx * scale)
}
