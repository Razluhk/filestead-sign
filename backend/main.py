"""Filestead Sign ExApp entry point (phase 1: walking skeleton).

Serves the built SPA from frontend/dist through fixed mounts (/js, /css,
/assets), registers the top-menu entry with script+style, exposes the REST
API under /api/v1 and migrates the SQLite schema on startup.

Required environment: APP_ID, APP_VERSION, APP_SECRET, APP_PORT,
NEXTCLOUD_URL (see docs/INSTALL.md). Optional:
FILESTEAD_SIGN_DATA_DIR overrides the data directory (defaults to the ExApp
persistent storage inside the container, or <repo>/var/data on the host).
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
from contextlib import asynccontextmanager
from pathlib import Path

# Module workers (pdf.js) refuse to run unless .mjs ships as JavaScript;
# the Windows mimetypes registry does not know the extension.
mimetypes.add_type("text/javascript", ".mjs")

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from nc_py_api import NextcloudApp
from nc_py_api.ex_app import AppAPIAuthMiddleware, LogLvl, run_app, set_handlers

from filestead_sign import __version__, db
from filestead_sign.assets import bundle_paths
from filestead_sign.api import MAX_PDF_BYTES, router as api_router

# Version single source is filestead_sign/__init__.py; provide runtime defaults
# so a container needs no redundant APP_VERSION/APP_ID environment.
os.environ.setdefault("APP_ID", "filestead_sign")
os.environ.setdefault("APP_VERSION", __version__)
from filestead_sign.api.public import PublicResponseHeadersMiddleware, rate_limit
from filestead_sign.core import ca as core_ca
from filestead_sign.core import retention as core_retention
from filestead_sign.middleware import RequestBodyLimitMiddleware
from filestead_sign.api.public import router as public_router

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIST = BASE_DIR.parent / "frontend" / "dist"
RETENTION_INTERVAL_SECONDS = 6 * 60 * 60


def data_dir() -> Path:
    env = os.environ.get("FILESTEAD_SIGN_DATA_DIR")
    if env:
        return Path(env)
    try:
        from nc_py_api.ex_app import persistent_storage

        return Path(persistent_storage())
    except Exception:
        return BASE_DIR.parent / "var" / "data"


def _secure_data_storage(storage_dir: Path, database_path: Path | None = None) -> None:
    """Restrict workflow data to the container user, including upgrades."""
    storage_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(storage_dir, 0o700)
        if database_path is not None and database_path.exists():
            os.chmod(database_path, 0o600)
    except OSError:
        logger.warning("could not tighten data-storage permissions", exc_info=True)


def _retention_files_for_owner(owner: str):
    nc = NextcloudApp()
    nc.set_user(owner)
    return nc.files


async def _retention_loop(db_path: Path) -> None:
    """Run enabled retention policies periodically without delaying startup."""
    await asyncio.sleep(60)
    while True:
        try:
            await asyncio.to_thread(
                core_retention.run_automatic,
                str(db_path),
                _retention_files_for_owner,
            )
        except Exception:  # noqa: BLE001 - scheduler must survive one failed cycle
            logger.warning("automatic retention cycle failed", exc_info=True)
        await asyncio.sleep(RETENTION_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db_path = data_dir() / "filestead_sign.db"
    _secure_data_storage(app.state.db_path.parent)
    conn = db.connect(app.state.db_path)
    try:
        version = db.migrate(conn)
    finally:
        conn.close()
    _secure_data_storage(app.state.db_path.parent, app.state.db_path)
    logger.info("database ready at %s (schema v%s)", app.state.db_path, version)
    # Generate the signing material now rather than inside the first
    # signing request, so no two requests can ever race for it.
    ca_dir = app.state.db_path.parent / "ca"
    core_ca.ensure_signing_material(ca_dir)
    # Installations predating the permission fix hold world-readable key
    # material; repair it on every start rather than only on first creation.
    core_ca.tighten_permissions(ca_dir)
    set_handlers(app, enabled_handler)
    retention_task = asyncio.create_task(_retention_loop(app.state.db_path))
    try:
        yield
    finally:
        retention_task.cancel()
        try:
            await retention_task
        except asyncio.CancelledError:
            pass


APP = FastAPI(lifespan=lifespan)

# Defence-in-depth body cap for signing endpoints: the signature image
# (<=2 MB) is base64 in a JSON body, so anything much larger is abuse. The
# middleware enforces the limit for both fixed-length and chunked requests;
# per-field max_length and decode-time checks are the deeper guards.
MAX_SIGN_BODY = 4 * 1024 * 1024
MAX_PDF_UPLOAD_BODY = MAX_PDF_BYTES + 1024 * 1024
MAX_PUBLIC_JSON_BODY = 64 * 1024
MAX_INTERNAL_JSON_BODY = 1024 * 1024


# The /s/* routes are public by design (the token IS the credential); the
# AppAPI proxy forwards them without user auth, so exempt them here too.
APP.add_middleware(
    RequestBodyLimitMiddleware,
    max_bytes=MAX_SIGN_BODY,
    upload_max_bytes=MAX_PDF_UPLOAD_BODY,
    public_json_max_bytes=MAX_PUBLIC_JSON_BODY,
    json_max_bytes=MAX_INTERNAL_JSON_BODY,
)
APP.add_middleware(AppAPIAuthMiddleware, disable_for=["s/*"])
APP.add_middleware(PublicResponseHeadersMiddleware)
APP.include_router(api_router)
APP.include_router(public_router)
APP.mount("/img", StaticFiles(directory=BASE_DIR / "img"), name="img")
for _sub in ("js", "css", "assets"):
    _dir = FRONTEND_DIST / _sub
    if _dir.is_dir():
        APP.mount(f"/{_sub}", StaticFiles(directory=_dir), name=_sub)
if not (FRONTEND_DIST / "js").is_dir():
    logger.warning("frontend/dist missing - build the SPA first (cd frontend; npm run build)")


def _bundle_paths() -> tuple[str, str]:
    """Return (script, style) paths of the built bundle, without extensions.

    Filenames carry a content hash (vite config), so every deploy yields a
    new URL - that defeats both the AppAPI server-side static cache and the
    browser cache.
    """
    # Resolve the current build from Vite's manifest. Picking the
    # lexicographically last asset is unsafe when a copy-based deployment
    # leaves older hashed bundles beside the current one.
    return bundle_paths(FRONTEND_DIST)


def _public_spa_page() -> HTMLResponse:
    """Standalone SPA shell for external signers and receipt holders.

    Serves the regular ESM bundle as a proper module script; the SPA reads
    its token from the URL path itself, so nothing user-controlled is
    reflected into this HTML.
    """
    try:
        script, style = _bundle_paths()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    proxy = "/index.php/apps/app_api/proxy/filestead_sign"
    html = f"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Filestead Sign - Unterschrift</title>
<link rel="stylesheet" href="{proxy}/{style}.css">
</head>
<body>
<div id="filestead-sign-public"></div>
<script type="module" src="{proxy}/{script}.mjs"></script>
</body>
</html>"""
    # Nextcloud attaches its restrictive default CSP (default-src 'none')
    # to proxied responses unless the ExApp sends its own policy.
    csp = (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; img-src 'self' data: blob:; font-src 'self'; "
        "worker-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'"
    )
    return HTMLResponse(html, headers={"Content-Security-Policy": csp})


@APP.get(
    "/s/receipt/{token}",
    response_class=HTMLResponse,
    dependencies=[Depends(rate_limit)],
)
def receipt_page(token: str) -> HTMLResponse:
    return _public_spa_page()


@APP.get("/s/{token}", response_class=HTMLResponse, dependencies=[Depends(rate_limit)])
def public_page(token: str) -> HTMLResponse:
    return _public_spa_page()


def enabled_handler(enabled: bool, nc: NextcloudApp) -> str:
    try:
        if enabled:
            script, style = _bundle_paths()
            nc.ui.resources.set_script("top_menu", "filestead_sign", script)
            nc.ui.resources.set_style("top_menu", "filestead_sign", style)
            nc.ui.top_menu.register("filestead_sign", "Filestead Sign", "img/app.svg")
            nc.log(LogLvl.INFO, "Filestead Sign enabled")
        else:
            try:
                script, style = _bundle_paths()
                nc.ui.resources.delete_script("top_menu", "filestead_sign", script)
                nc.ui.resources.delete_style("top_menu", "filestead_sign", style)
            except RuntimeError:
                pass  # no build present - nothing was registered from it
            nc.ui.top_menu.unregister("filestead_sign")
            nc.log(LogLvl.INFO, "Filestead Sign disabled")
    except Exception as exc:  # noqa: BLE001 - AppAPI expects the reason as string
        return str(exc)
    return ""


if __name__ == "__main__":
    run_app("main:APP", log_level="info")
