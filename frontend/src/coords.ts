// Coordinate conversion between the pdf-elements editor and the database.
//
// The editor works in PDF points with a TOP-LEFT origin (1 CSS px = 1 pt at
// scale 1, verified in spike A). The database and pyHanko use PDF points with
// a BOTTOM-LEFT origin. These are exact inverses; extracting them here keeps
// the one subtle piece of geometry in a single tested place instead of
// duplicated across the three viewer components.

export const DEFAULT_PAGE_HEIGHT = 841.89 // A4 height in PDF points

export function round2(v: number): number {
  return Math.round(v * 100) / 100
}

/** Height in PDF points of a page, falling back to A4 when unknown. */
export function pageHeightOf(
  pageSizes: [number, number][] | null | undefined,
  page: number,
): number {
  return pageSizes?.[page]?.[1] ?? DEFAULT_PAGE_HEIGHT
}

/** Stored bottom-left y -> editor top-left y for a field of height h. */
export function dbYToEditorY(pageHeight: number, dbY: number, h: number): number {
  return pageHeight - dbY - h
}

/** Editor top-left y -> stored bottom-left y (rounded to 2 dp). */
export function editorYToDbY(pageHeight: number, editorY: number, h: number): number {
  return round2(pageHeight - editorY - h)
}
