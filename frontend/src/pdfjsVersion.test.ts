import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

/**
 * pdf.js refuses to start when its API and worker versions differ, and the
 * failure is silent from the outside: the viewer simply never fetches a
 * document, and the only trace is an unhandled rejection in the browser
 * console reading "The API version X does not match the Worker version Y".
 *
 * `@libresign/pdf-elements` ships a pre-built bundle with its own copy of
 * pdf.js baked in. `scripts/patch-pdf-elements.mjs` replaces that import with
 * the separately pinned pdfjs-dist package, so the API and worker can both be
 * updated when pdf.js publishes a security release.
 *
 * This test guards both sides. It prevents the old bundled API from silently
 * returning and ensures the installed API and copied worker have one exact
 * version.
 */
const PDF_ELEMENTS = 'node_modules/@libresign/pdf-elements'

function installedPdfjsVersion(): string {
  return JSON.parse(readFileSync('node_modules/pdfjs-dist/package.json', 'utf8')).version
}

function pdfElementsEntry(): string {
  return readFileSync(`${PDF_ELEMENTS}/dist/index.mjs`, 'utf8')
}

describe('pdf.js API and worker versions', () => {
  it('loads the pinned pdfjs-dist API instead of the vulnerable bundled copy', () => {
    const installed = installedPdfjsVersion()
    const project = JSON.parse(readFileSync('package.json', 'utf8'))
    const source = pdfElementsEntry()

    expect(installed).toBe(project.dependencies['pdfjs-dist'])
    expect(source).toContain('import("pdfjs-dist/legacy/build/pdf.mjs")')
    expect(source).toContain(
      'import("pdfjs-dist/legacy/build/pdf.worker.min.mjs?url")',
    )
    expect(source).not.toMatch(/import\("\.\/pdf-[^"]+\.mjs"\)/)
  })

  it('uses the installed package version for the deployed worker URL', () => {
    const postbuild = readFileSync('scripts/postbuild.mjs', 'utf8')
    const main = readFileSync('src/main.ts', 'utf8')

    expect(postbuild).toContain(
      'node_modules/pdfjs-dist/legacy/build/pdf.worker.min.mjs',
    )
    expect(postbuild).toContain('pdf.worker-${pdfjsVersion}.min.mjs')
    expect(main).toContain('pdf.worker-${__PDFJS_VERSION__}.min.mjs')
  })
})
