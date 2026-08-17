import { readFile, writeFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const packagePath = path.join(
  root,
  'node_modules',
  '@libresign',
  'pdf-elements',
  'package.json',
)
const bundlePath = path.join(
  root,
  'node_modules',
  '@libresign',
  'pdf-elements',
  'dist',
  'index.mjs',
)

const metadata = JSON.parse(await readFile(packagePath, 'utf8'))
if (metadata.version !== '1.2.5') {
  throw new Error(
    `Unsupported @libresign/pdf-elements version ${metadata.version}; review the placement guard`,
  )
}

const bundle = await readFile(bundlePath, 'utf8')
const bundledPdfApi = 'import("./pdf-BVsNJFoJ.mjs")'
const safePdfApi = 'import("pdfjs-dist/legacy/build/pdf.mjs")'
const bundledPdfWorker = 'import("./pdf.worker.min-DZtjgOf_.mjs")'
const safePdfWorker = 'import("pdfjs-dist/legacy/build/pdf.worker.min.mjs?url")'
const patchedMarker =
  'updatePreviewFromClientPoint(e, t) {\n\t\t\tif (!this.isAddingMode || !this.previewElement) return !1;'
const originalMarker = 'updatePreviewFromClientPoint(e, t) {\n\t\t\tlet n = null;'

let patchedBundle = bundle
if (!patchedBundle.includes(safePdfApi)) {
  if (!patchedBundle.includes(bundledPdfApi)) {
    throw new Error('Expected bundled pdf.js API import was not found')
  }
  patchedBundle = patchedBundle.replace(bundledPdfApi, safePdfApi)
}
if (!patchedBundle.includes(safePdfWorker)) {
  if (!patchedBundle.includes(bundledPdfWorker)) {
    throw new Error('Expected bundled pdf.js worker import was not found')
  }
  patchedBundle = patchedBundle.replace(bundledPdfWorker, safePdfWorker)
}

if (!patchedBundle.includes(patchedMarker)) {
  if (!patchedBundle.includes(originalMarker)) {
    throw new Error('Expected pdf-elements placement code was not found')
  }
  patchedBundle = patchedBundle.replace(
    originalMarker,
    `${patchedMarker}\n\t\t\tlet n = null;`,
  )
}

if (patchedBundle !== bundle) {
  await writeFile(bundlePath, patchedBundle, 'utf8')
  process.stdout.write('Applied pdf-elements compatibility and security patches\n')
} else {
  process.stdout.write('pdf-elements patches already applied\n')
}
