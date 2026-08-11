import { readFileSync, readdirSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

/**
 * pdf.js refuses to start when its API and worker versions differ, and the
 * failure is silent from the outside: the viewer simply never fetches a
 * document, and the only trace is an unhandled rejection in the browser
 * console reading "The API version X does not match the Worker version Y".
 *
 * The API is NOT the pdfjs-dist we install. `@libresign/pdf-elements` ships
 * a pre-built bundle with its own copy of pdf.js baked in, so an npm
 * `overrides` entry cannot reach it. The only thing our pdfjs-dist decides
 * is which worker `scripts/postbuild.mjs` copies into dist and which URL
 * `main.ts` points `setWorkerPath` at.
 *
 * So the pin has to follow the bundle, not the other way round. This test is
 * the guard: it caught nothing when the pin was raised to 6.2.108 in
 * b23a330 because it did not exist yet, and the viewer was dead on the test
 * station for days without a single unit test noticing.
 */
const PDF_ELEMENTS = 'node_modules/@libresign/pdf-elements'

function installedPdfjsVersion(): string {
  return JSON.parse(readFileSync('node_modules/pdfjs-dist/package.json', 'utf8')).version
}

function bundledPdfSource(): string {
  const bundle = readdirSync(`${PDF_ELEMENTS}/dist`).find(
    (name) => name.startsWith('pdf-') && name.endsWith('.mjs'),
  )
  expect(bundle, 'pdf-elements no longer ships a pdf-*.mjs bundle').toBeTruthy()
  return readFileSync(`${PDF_ELEMENTS}/dist/${bundle}`, 'utf8')
}

describe('pdf.js API and worker versions', () => {
  it('pins pdfjs-dist to the version pdf-elements has baked in', () => {
    const installed = installedPdfjsVersion()
    const source = bundledPdfSource()
    const found = new RegExp(`(^|[^\\d.])${installed.replace(/\./g, '\\.')}([^\\d.]|$)`).test(
      source,
    )

    expect(
      found,
      `pdfjs-dist is pinned to ${installed}, but @libresign/pdf-elements' bundle ` +
        'does not contain that version. The worker copied into dist would not ' +
        'match the API, and the PDF viewer would never load a document.',
    ).toBe(true)
  })

  it('ships a worker for exactly that version', () => {
    // postbuild.mjs copies node_modules/pdfjs-dist/legacy/build/pdf.worker.min.mjs
    // and names it after this version; main.ts asks for the same name.
    const installed = installedPdfjsVersion()
    const workerPackage = JSON.parse(
      readFileSync('node_modules/pdfjs-dist/package.json', 'utf8'),
    )
    expect(workerPackage.version).toBe(installed)
  })
})
