// Design lab entry (dev-only, never part of the production build: vite's
// build input stays index.html). Loads the real fonts and the real stylesheet
// so lab.html renders exactly what the app renders.
import '@fontsource-variable/fraunces/opsz.css'
import '@fontsource-variable/hanken-grotesk/wght.css'
import '@fontsource/ibm-plex-mono/400.css'
import '@fontsource/ibm-plex-mono/500.css'
import '@fontsource/caveat/latin-600.css'
import '@fontsource/caveat/latin-ext-600.css'
import '@fontsource/allura/latin-400.css'
import '@fontsource/allura/latin-ext-400.css'
import '@fontsource/kalam/latin-400.css'
import '@fontsource/kalam/latin-ext-400.css'
import './style.css'

// Stand-in for the pdf.js page canvas so the viewer area has realistic mass.
const pageStyle = document.createElement('style')
pageStyle.textContent = `
  .lab-page {
    position: relative;
    width: 595px;
    height: 842px;
    margin: 0 auto;
    background: #fff;
    box-shadow: 0 10px 30px rgba(0, 0, 0, 0.5);
    background-image: repeating-linear-gradient(
      transparent 0 78px,
      rgba(0, 0, 0, 0.07) 78px 79px
    );
  }
`
document.head.appendChild(pageStyle)
