import { createApp } from 'vue'
import { setWorkerPath } from '@libresign/pdf-elements'
// Self-hosted OFL fonts (CSP font-src 'self'): Fraunces = engraved display,
// Hanken Grotesk = body, IBM Plex Mono = cryptographic/technical data.
import '@fontsource-variable/fraunces/opsz.css'
import '@fontsource-variable/hanken-grotesk/wght.css'
import '@fontsource/ibm-plex-mono/400.css'
import '@fontsource/ibm-plex-mono/500.css'
// Handwriting faces for typed signatures. Same families, weights and subsets
// the backend stamps with (backend/filestead_sign/fonts/fonts.json), so the
// preview shows what the PDF will actually carry. latin + latin-ext because
// that is exactly what the merged TTFs cover.
import '@fontsource/caveat/latin-600.css'
import '@fontsource/caveat/latin-ext-600.css'
import '@fontsource/allura/latin-400.css'
import '@fontsource/allura/latin-ext-400.css'
import '@fontsource/kalam/latin-400.css'
import '@fontsource/kalam/latin-ext-400.css'
import './style.css'
import App from './App.vue'
import PublicReceiptView from './components/PublicReceiptView.vue'
import PublicSignView from './components/PublicSignView.vue'
import { PROXY_BASE } from './api'
import { followEmbeddedContent } from './embeddedHost'

// Point pdf.js at the worker copy that scripts/postbuild.mjs places into
// dist/assets/. The filename carries the pdfjs version: API and worker
// versions must match exactly, and a version change busts the caches.
setWorkerPath(`${PROXY_BASE}/assets/pdf.worker-${__PDFJS_VERSION__}.min.mjs`)

// Public sign page (phase 4): the backend serves /s/<token> with a
// #filestead-sign-public host div; the token comes from the URL path.
const publicHost = document.getElementById('filestead-sign-public')
const receiptMatch = window.location.pathname.match(/\/s\/receipt\/([^/?#]+)/)
const signingMatch = window.location.pathname.match(/\/s\/([^/?#]+)/)
if (publicHost && receiptMatch) {
  createApp(PublicReceiptView, { token: receiptMatch[1] }).mount(publicHost)
} else if (publicHost && signingMatch) {
  createApp(PublicSignView, { token: signingMatch[1] }).mount(publicHost)
} else {
  // Inside the Nextcloud embedded page there is no #app div - create our
  // own container and attach it to the NC content area (or body fallback).
  let host = document.getElementById('app')
  if (!host) {
    host = document.createElement('div')
    host.id = 'app'
    ;(document.getElementById('app-content') ?? document.body).appendChild(host)
  }
  // AppAPI's embedded #content is a flex row, and a flex item only stretches
  // on the CROSS axis - on the main axis it shrinks to its content. Without
  // this the app rendered at its fit-content width (~1050px of a 1584px
  // container) and looked like it occupied half the screen.
  host.classList.add('filestead-sign-host')
  createApp(App).mount(host)
  // AppAPI creates its embedded #content asynchronously. Until then, the
  // Nextcloud shell is the only mount target; once the embedded container
  // appears, move the already-mounted Vue root into it so the empty fixed
  // overlay cannot cover the application and intercept every click.
  followEmbeddedContent(host)
}
