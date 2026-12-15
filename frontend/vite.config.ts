/// <reference types="vitest/config" />
import { readFileSync } from 'node:fs'
import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'

// pdfjs-dist MUST stay pinned to the version @libresign/pdf-elements has
// BAKED INTO its pre-built bundle. The npm `overrides` entry cannot reach
// that bundle - it only steers module resolution - so raising the pin does
// not upgrade the API. It only copies a newer worker into dist, and pdf.js
// then refuses to start ("The API version X does not match the Worker
// version Y"): the viewer never fetches a document and nothing else reports
// an error. src/pdfjsVersion.test.ts guards the pin.
//
// KNOWN, UNFIXED: the bundled pdf.js carries GHSA-hq66-cqwq-w95j (arbitrary
// JS execution from a malicious PDF). Raising this pin does NOT close it -
// the vulnerable copy lives inside pdf-elements, which is why `npm audit`
// keeps reporting it either way. Closing it needs a pdf-elements release
// built against pdf.js 6 (1.2.5 is the newest today) or dropping the
// dependency.
const pdfjsVersion: string = JSON.parse(
  readFileSync('node_modules/pdfjs-dist/package.json', 'utf8'),
).version

// Hashed output names: the ExApp backend reads the actual filenames from
// dist/ at enable time and registers them with Nextcloud (enabled_handler).
// A new hash per deploy defeats BOTH static caches (AppAPI server-side and
// the browser's long max-age).
export default defineConfig({
  plugins: [vue()],
  base: './',
  define: {
    __PDFJS_VERSION__: JSON.stringify(pdfjsVersion),
  },
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts'],
  },
  build: {
    manifest: true,
    cssCodeSplit: false,
    rollupOptions: {
      output: {
        // Nextcloud injects the registered script WITHOUT type="module",
        // and pdf.js v5 breaks when squeezed into an IIFE (import.meta
        // becomes {}). So: build native ESM as .mjs, and let postbuild
        // generate a tiny hashed CLASSIC loader (.js) whose only job is
        // `import('./filestead-sign-<hash>.mjs')` - dynamic import is legal in
        // classic scripts and resolves relative to the script URL.
        entryFileNames: 'js/filestead-sign-[hash].mjs',
        chunkFileNames: 'js/filestead-sign-[name]-[hash].mjs',
        assetFileNames: (assetInfo) => {
          const names: string[] = assetInfo.names ?? []
          return names.some((n) => n.endsWith('.css'))
            ? 'css/filestead-sign-[hash].css'
            : 'assets/[name]-[hash][extname]'
        },
      },
    },
  },
})
