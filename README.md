# Filestead Sign

Self-hosted e-signature app for Nextcloud, built as an ExApp (AppAPI):
pick or upload a PDF, place signature fields per drag and drop, assign
internal (Nextcloud) and external signers, collect cryptographically
sealed signatures (PAdES via pyHanko), and get the signed PDF written back
next to the original in Nextcloud. External signers sign through tokenized
links on a standalone page - no Nextcloud account needed.

Filestead Sign applies a visible electronic signature plus a PAdES signature
from a self-generated application CA. This supports document-integrity
validation, but does not establish the natural signer's identity and is not
an AES or QES. Legal suitability depends on the document and applicable
form requirements; see [docs/GDPR.md](docs/GDPR.md).

Draft owners can optionally run a local "Datenschutz-Check" through a separate
private `dsvgo-helper` container. It reports supported structured identifiers
and checksum-supported OCR suspicions as page-local spans without returning or
persisting values. It is a manual review aid only: it does not run OCR, redact
content, detect all personal data, or establish GDPR compliance.

## Why not LibreSign?

LibreSign breaks in customized/hardened Nextcloud instances because it
downloads its dependencies (Java, PDFtk, JSignPdf, CFSSL) at runtime
inside the Nextcloud PHP process. Filestead Sign takes the opposite approach:
everything ships inside its own container image, zero runtime downloads,
and the only coupling to Nextcloud is the narrow AppAPI surface.

## Documentation

| Document | Content |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | components, data flow, schema, trade-offs |
| [docs/API.md](docs/API.md) | REST endpoints, auth, error codes, limits |
| [docs/INSTALL.md](docs/INSTALL.md) | installation on a Plesk server: image, container, AppAPI registration, verification |
| [docs/INTEGRATION.md](docs/INTEGRATION.md) | every Nextcloud/AppAPI pitfall, upgrade re-test list |
| [docs/SCALING.md](docs/SCALING.md) | limits, footprint, ceiling |
| [docs/GDPR.md](docs/GDPR.md) | operator data inventory, transparency, retention, rights, signature scope |
| [docs/TESTING.md](docs/TESTING.md) | synthetic German document corpus, PDF profiles, scope and privacy rules |
| [CHANGELOG.md](CHANGELOG.md) | changes per version |

## Quick start (development)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -e "backend[dev]"
cd frontend; npm install; npm run build
```

To run the backend against a Nextcloud of your own, set the same values the
AppAPI registration uses and start it directly:

```powershell
$env:APP_ID = "filestead_sign"
$env:APP_VERSION = "0.3.22"        # must match backend/filestead_sign/__init__.py
$env:APP_SECRET = "<dev-secret>"   # must match the app_api:app:register call
$env:APP_HOST = "0.0.0.0"
$env:APP_PORT = "23000"
$env:NEXTCLOUD_URL = "http://localhost:8090"
$env:FILESTEAD_SIGN_DATA_DIR = "$PWD\var\data"   # keep dev data in the repo (git-ignored)
.venv\Scripts\python backend\main.py
```

AppAPI caches ExApp statics per version hash, so bump the version in
`backend/filestead_sign/__init__.py` on every frontend deploy and re-register the
app; otherwise Nextcloud keeps serving the previously cached js/css. The full
registration procedure, including the route table, is in
[docs/INSTALL.md](docs/INSTALL.md).

## Verification

```powershell
cd backend; ..\.venv\Scripts\python -m pytest    # db, privacy export, signing core, guards, API routes
cd frontend; npm test                            # coordinate conversion, API client
cd frontend; npm run build                       # type check (vue-tsc) plus production bundle
ruff check backend scripts                       # lint gate (clean)
```

Every gate reports its own totals. They are not repeated here on purpose:
counts in prose go stale silently, and this project has already shipped one
release that quoted a "green" smoke run which had in fact been failing for
two phases.

The backend route tests (`tests/test_api_routes.py`) exercise the REST
endpoints in-process with FastAPI's TestClient, faking Nextcloud files and
notifications while using the real database and signing core - no running
container needed. `tests/conftest.py` holds the fake and fixtures.

## Repository layout

```
backend/          Python ExApp: core/ (signing domain), db/, api/, main.py
frontend/         Vue 3 SPA (editor, inbox, sign views, public sign page)
scripts/          the two build/verification helpers the product itself needs
docs/             the documentation set above
Dockerfile        multi-stage image (SPA build + Python runtime)
```

## License

AGPL-3.0-or-later (see [LICENSE](LICENSE)). The field editor builds on
[@libresign/pdf-elements](https://github.com/LibreSign/pdf-elements)
(AGPL-3.0-or-later) by LibreCode coop.
