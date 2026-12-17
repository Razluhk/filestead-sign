/// <reference types="vitest/config" />
import { readFileSync } from 'node:fs'
import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'

// @libresign/pdf-elements ships a pre-built bundle with its own copy of
// pdf.js. scripts/patch-pdf-elements.mjs redirects that bundle to the
// pdfjs-dist package pinned here, so the API and the worker copied into dist
// always have the same version (pdf.js refuses to start otherwise: "The API
// version X does not match the Worker version Y", and the viewer silently
// never fetches a document) and pdf.js security releases do not have to wait
// for a pdf-elements release. src/pdfjsVersion.test.ts guards both sides.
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
