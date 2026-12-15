# Nextcloud integration

How Filestead Sign attaches to Nextcloud, what the platform actually provides,
and every integration pitfall we hit while building it (NC 34.0.1,
AppAPI bundled, nc_py_api 0.30). Read this before touching the
registration, the bundle pipeline, or a customized target instance.

## What the host platform provides

- AppAPI proxies HTTP to the ExApp under
  `/apps/app_api/proxy/filestead_sign/...` and injects the authenticated user.
- `nc.ui.top_menu` / `nc.ui.resources` put the app into the NC navigation
  and load our script+style on the embedded page.
- nc_py_api gives files (WebDAV), users, notifications - always scoped to
  a user we choose (`set_user`), which is how owner-scoped file I/O works.

## What does NOT exist (so we built around it)

- No ExApp UI page of its own inside NC: the embedded page is an empty NC
  shell that loads registered scripts. Our SPA creates its own container
  div (there is no `#app`).
- No module scripts on the embedded page: NC injects registered scripts as
  classic `defer` tags.
- No automatic cache busting for ExApp statics.
- No public pages: anything outside the proxy needs its own HTML, which
  the ExApp serves itself (`/s/<token>`).

## Registration pitfalls (all verified the hard way)

1. `routes` MUST be declared in the register payload. Without them the
   proxy answers 404 for every request to the ExApp.
2. `access_level` in `--json-info` MUST be numeric (0=PUBLIC, 1=USER,
   2=ADMIN). The string form shown in the info.xml docs is stored
   unvalidated and makes the proxy throw a TypeError 500.
3. Route order matters. Ours: `^/?s/.*` PUBLIC (with
   `bruteforce_protection` on 401/404/410/429), `^/?(js|css|assets|img)/.*`
   PUBLIC (the standalone page loads the bundle without a session),
   `.*` USER.
4. Quoting the payload is its own hazard. In bash, single-quote the whole
   JSON so nothing expands. In PowerShell 5.1, note that it does not escape
   inner quotes for native executables at all: build the JSON, escape the
   quotes by hand, and only then hand it to `occ`.

## Bundle pipeline (why it is shaped like this)

- pdf.js v5 cannot live in an IIFE (`import.meta` becomes `{}` in non-ESM
  output and the viewer silently stays blank). The build is native ESM.
- NC loads registered scripts as CLASSIC scripts, so postbuild generates a
  tiny hashed loader `js/filestead-sign-<hash>.js` whose only content is
  `import('./filestead-sign-<hash>.mjs')` - dynamic import is legal in classic
  scripts and resolves relative to the script URL. The backend registers
  the loader (`_bundle_paths`, suffix-filtered).
- Statics are cached TWICE: server-side by AppAPI (survives re-register,
  even with a new app version) and in the browser (long max-age; the `?v=`
  hash does NOT change with the ExApp version). Hashed filenames defeat
  both: every deploy produces new URLs. Deploy therefore means: build,
  replace backend, re-register (the enable handler publishes the new names).
- The pdf.js worker version must match the API version resolved by
  pdf-elements EXACTLY (a mismatch makes the viewer refuse to start).
  `pdfjs-dist` is pinned exactly and globally overridden so pdf-elements uses
  the same audited version. Postbuild copies that package's worker to
  `assets/pdf.worker-<version>.min.mjs`, and the backend serves `.mjs` as
  `text/javascript` (module workers refuse other MIME types; the Windows
  registry lacks the extension - `mimetypes.add_type` in main.py).

## Public page and CSP

Nextcloud attaches its restrictive default policy (`default-src 'none'`)
to proxied responses UNLESS the ExApp sends its own
`Content-Security-Policy` header - an existing header passes through.
Without one, the standalone sign page loads neither script nor style and
fails silently. The page ships a strict self-only policy and reflects
nothing user-controlled (the SPA reads the token from `location.pathname`).

The same proxy behaviour bites caching: it stamps proxied responses with
`Cache-Control: private, max-age=3600` unless the ExApp sets its own
Cache-Control. That is fine for the immutable hashed bundle, but the
document content endpoints serve bytes that CHANGE as signers sign, so they
must send `Cache-Control: no-store` - otherwise a client keeps serving the
stale pre-signing PDF for an hour (the viewer would show signer 2 the
document as it was before signer 1). Found by a manual walkthrough, not by
the tests; there is now a regression test asserting the header.

## What breaks on upstream updates, and how to re-test

Risk surface: AppAPI route matching/auth headers, the embedded page's
script injection, the proxy's header handling (CSP!), nc_py_api API
changes. After upgrading Nextcloud or nc_py_api, run the test suites
(`pytest` in backend, `npm test` and `npm run build` in frontend) and then
walk the deployment itself, because none of the above is reachable from a
test process:

1. The verification block in [INSTALL.md](INSTALL.md) section 5, ending on
   the public-route request that traverses the whole chain.
2. The embedded page loads the SPA inside Nextcloud.
3. A public link renders the standalone signing page in a session-less
   browser, and signing through it completes.

Those cover every pitfall listed above.
