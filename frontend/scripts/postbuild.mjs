// Post-build steps for the Nextcloud deployment:
//
// 1. Copy the pdf.js worker into dist/assets (the app points
//    setWorkerPath there - deterministic, cacheable, proxy-served).
// 2. Generate a hashed CLASSIC loader script next to the ESM entry.
//    Nextcloud injects registered scripts without type="module"; the
//    loader bridges that with a dynamic import(), which is legal in
//    classic scripts and resolves relative to the loader's own URL.
//    Backend registers js/<loader stem> (see _bundle_paths in main.py).
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'

mkdirSync('dist/assets', { recursive: true })
const pdfjsVersion = JSON.parse(
  readFileSync('node_modules/pdfjs-dist/package.json', 'utf8'),
).version
copyFileSync(
  'node_modules/pdfjs-dist/legacy/build/pdf.worker.min.mjs',
  `dist/assets/pdf.worker-${pdfjsVersion}.min.mjs`,
)

const manifest = JSON.parse(readFileSync('dist/.vite/manifest.json', 'utf8'))
const entryChunk = Object.values(manifest).find((c) => c.isEntry)
if (!entryChunk) {
  console.error('postbuild: no entry chunk in dist/.vite/manifest.json')
  process.exit(1)
}
const entry = entryChunk.file.replace(/^js\//, '')
const loader = entry.replace(/\.mjs$/, '.js')
writeFileSync(`dist/js/${loader}`, `import('./${entry}');\n`)
console.log(`postbuild: worker copied, loader dist/js/${loader} -> ${entry}`)
