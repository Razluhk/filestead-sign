import { describe, expect, it } from 'vitest'
import { MAX_SIGNATURE_IMAGE_BYTES, signatureImageError } from './signatureImage'

describe('signatureImageError', () => {
  it('accepts a PNG up to the server limit', () => {
    expect(signatureImageError({ type: 'image/png', size: MAX_SIGNATURE_IMAGE_BYTES })).toBeNull()
  })

  it('rejects another media type', () => {
    expect(signatureImageError({ type: 'image/jpeg', size: 100 })).toMatch(/PNG/)
  })

  it('rejects a PNG above the server limit before FileReader loads it', () => {
    expect(
      signatureImageError({ type: 'image/png', size: MAX_SIGNATURE_IMAGE_BYTES + 1 }),
    ).toMatch(/2 MB/)
  })
})
