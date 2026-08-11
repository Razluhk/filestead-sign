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
const patchedMarker =
  'updatePreviewFromClientPoint(e, t) {\n\t\t\tif (!this.isAddingMode || !this.previewElement) return !1;'
const originalMarker = 'updatePreviewFromClientPoint(e, t) {\n\t\t\tlet n = null;'

if (bundle.includes(patchedMarker)) {
  process.stdout.write('pdf-elements placement guard already applied\n')
} else if (bundle.includes(originalMarker)) {
  await writeFile(
    bundlePath,
    bundle.replace(
      originalMarker,
      `${patchedMarker}\n\t\t\tlet n = null;`,
    ),
    'utf8',
  )
  process.stdout.write('Applied pdf-elements placement guard\n')
} else {
  throw new Error('Expected pdf-elements placement code was not found')
}
