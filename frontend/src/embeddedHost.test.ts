import { describe, expect, it } from 'vitest'
import { selectEmbeddedContentHost } from './embeddedHost'

type FakeHost = {
  childElementCount: number
  contains: (node: unknown) => boolean
}

function host(childElementCount = 0, containedNodes: unknown[] = []): FakeHost {
  return {
    childElementCount,
    contains: (node) => containedNodes.includes(node),
  }
}

describe('selectEmbeddedContentHost', () => {
  it('selects the empty AppAPI overlay instead of the Nextcloud shell', () => {
    const appRoot = {}
    const overlay = host()
    const shell = host(2, [appRoot, overlay])

    expect(selectEmbeddedContentHost([shell, overlay], shell, appRoot)).toBe(overlay)
  })

  it('keeps selecting the AppAPI overlay after the app root was moved', () => {
    const appRoot = {}
    const overlay = host(1, [appRoot])
    const shell = host(2, [overlay, appRoot])

    expect(selectEmbeddedContentHost([shell, overlay], shell, appRoot)).toBe(overlay)
  })

  it('does not select unrelated populated content containers', () => {
    const appRoot = {}
    const shell = host(2)
    const unrelated = host(1)

    expect(selectEmbeddedContentHost([shell, unrelated], shell, appRoot)).toBeNull()
  })

  it('waits when only the outer Nextcloud content exists', () => {
    const appRoot = {}
    const shell = host(2, [appRoot])

    expect(selectEmbeddedContentHost([shell], null, appRoot)).toBeNull()
  })
})
