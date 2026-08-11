import { describe, expect, it } from 'vitest'
import {
  DEFAULT_HAND_STYLE,
  HAND_STYLES,
  SIGNATURE_CAPTION,
  fitFontSize,
  handStyle,
} from './signatureStyles'

describe('hand styles', () => {
  it('offers exactly the faces the backend ships', () => {
    expect(HAND_STYLES.map((s) => s.key)).toEqual(['caveat', 'allura', 'kalam'])
  })

  it('falls back to the default face for an unknown key', () => {
    expect(handStyle('comic-sans').key).toBe(DEFAULT_HAND_STYLE)
  })
})

describe('fitFontSize', () => {
  it('scales down when the name is wider than the field', () => {
    const size = fitFontSize({ width: 400, height: 100 }, 100, 200, 100)
    expect(size).toBeLessThan(100)
  })

  it('is limited by the tighter axis', () => {
    const wide = fitFontSize({ width: 1000, height: 100 }, 100, 200, 1000)
    const tall = fitFontSize({ width: 100, height: 1000 }, 100, 1000, 200)
    expect(wide).toBeCloseTo(tall, 5)
  })

  it('returns zero when there is nothing to measure', () => {
    expect(fitFontSize({ width: 0, height: 0 }, 100, 200, 100)).toBe(0)
  })
})

describe('signature caption', () => {
  it('carries no date', () => {
    // A German signature block dates itself in a "Ort, Datum" line or a date
    // field, not under the name.
    expect(SIGNATURE_CAPTION).toBe('Elektronisch signiert')
    expect(SIGNATURE_CAPTION).not.toMatch(/\d/)
  })
})

describe('browserTimeZone', () => {
  it('reports an IANA zone the backend will accept', async () => {
    const { browserTimeZone } = await import('./api')
    const zone = browserTimeZone()
    expect(zone).toBeTruthy()
    // Same shape the API validator enforces.
    expect(zone).toMatch(/^[A-Za-z][A-Za-z0-9+_-]*(?:\/[A-Za-z0-9+_-]+){0,2}$/)
  })
})
