import { describe, expect, it } from 'vitest'
import {
  DEFAULT_PAGE_HEIGHT,
  dbYToEditorY,
  editorYToDbY,
  pageHeightOf,
  round2,
} from './coords'

describe('round2', () => {
  it('rounds to two decimals', () => {
    expect(round2(1.005)).toBe(1)
    expect(round2(511.888)).toBe(511.89)
    expect(round2(100)).toBe(100)
  })
})

describe('pageHeightOf', () => {
  it('returns the stored page height', () => {
    expect(pageHeightOf([[595.28, 841.89], [420, 300]], 1)).toBe(300)
  })

  it('falls back to A4 when sizes are missing or out of range', () => {
    expect(pageHeightOf(null, 0)).toBe(DEFAULT_PAGE_HEIGHT)
    expect(pageHeightOf([[595, 841.89]], 5)).toBe(DEFAULT_PAGE_HEIGHT)
  })
})

describe('y-axis conversion (top-left editor <-> bottom-left PDF)', () => {
  it('matches the documented case: editor y=270, h=60 on A4 -> db 511.89', () => {
    // The regression from the review: a field dropped at the top-left y of
    // 270 must be stored at the bottom-left y of 841.89 - 270 - 60.
    expect(editorYToDbY(841.89, 270, 60)).toBe(511.89)
    expect(dbYToEditorY(841.89, 511.89, 60)).toBe(270)
  })

  it('is an exact inverse across a range of positions', () => {
    const pageHeight = 841.89
    for (const editorY of [0, 12.5, 270, 400.25, 781.89]) {
      for (const h of [24, 35, 60]) {
        const stored = editorYToDbY(pageHeight, editorY, h)
        expect(dbYToEditorY(pageHeight, stored, h)).toBeCloseTo(editorY, 2)
      }
    }
  })

  it('places a field flush at the page bottom at db y=0', () => {
    const pageHeight = 841.89
    const h = 60
    expect(editorYToDbY(pageHeight, pageHeight - h, h)).toBe(0)
  })

  it('places a field flush at the page top just below the height', () => {
    const pageHeight = 841.89
    const h = 60
    expect(editorYToDbY(pageHeight, 0, h)).toBe(round2(pageHeight - h))
  })
})
