# Architecture

## System overview

Filestead Sign is a Nextcloud ExApp (AppAPI): a self-contained container that
talks to Nextcloud only through the narrow AppAPI surface. Nothing runs
inside the Nextcloud PHP process, and nothing is downloaded at runtime -
the two properties that make LibreSign fragile in customized instances.

```
Browser (NC user)          Browser (external signer)
      |                          |
      v                          | bearer URL, no NC account
Nextcloud ---- AppAPI proxy /apps/app_api/proxy/filestead_sign/... ----+
  | embedded page                                                 |
  | (top menu)              +---------- filestead_sign container ------v----+
  |                         |  FastAPI (nc_py_api)                     |
  +--- files, users, -------|   /api/v1/*   USER routes (SPA)          |
       notifications        |   /s/<token>* PUBLIC routes (external)   |
       (nc_py_api,          |   /js /css /assets /img  static bundle   |
        owner-scoped)       |  core/  pure signing domain (pyHanko)    |
                            |  db/    SQLite (envelopes, fields, ...)  |
                            |  /data  volume: SQLite + app CA          |
                            +------------------------------------------+
```

## Component breakdown

- `backend/main.py` - ExApp entry: AppAPI handlers (heartbeat/init/enabled),
  static mounts for the built SPA, the standalone public page, DB migration
  on startup.
- `backend/filestead_sign/core/` - NC-agnostic signing domain (decision D8, no
  nc_py_api imports): `ca.py` self-generates the app CA + signing cert on
  first use; `signing.py` stamps field appearances and applies PAdES
  signatures via pyHanko; `validate_document` checks any PDF against the CA;
  `privacy_review.py` extracts only existing PDF text and validates the
  span-only response from the private DSGVO helper.
- `backend/filestead_sign/db/` - SQLite layer: `PRAGMA user_version` migrations,
  one module per aggregate (envelopes, documents, signers, fields,
  signatures) with an append-only `audit_event` trail.
- `backend/filestead_sign/api/` - REST v1 for the SPA (USER auth via AppAPI) and
  `public.py` for token-authenticated external signers (rate-limited).
- `frontend/` - Vue 3 SPA (list/editor/sign views) built by Vite as an ESM
  bundle plus a hashed classic loader (see INTEGRATION.md for why).

## Data flow: one signing pass

1. Signer submits appearance (drawn PNG / typed name / uploaded PNG).
2. Cheap validation (envelope out, not signed yet, signer's turn), then the
   task is CLAIMED atomically (`signer.claimed_at` via conditional UPDATE).
   Only the request that won the claim continues - the pass does slow I/O
   before it can write its status, so the status check alone would let two
   parallel requests both sign.
3. Backend downloads the document's current state from the OWNER's files
   (`NextcloudApp().set_user(owner)` - signers need no share) and verifies
   its SHA-256 against the recorded hash. The files are editable outside
   Filestead Sign; a swapped document must not inherit the signatures the
   database attributes to the previous signers. Mismatch -> 409.
4. `sign_for_signer` opens ONE incremental update: all of the signer's
   visual stamps (date, text, initials, checkbox, extra signature fields)
   plus exactly ONE cryptographic PAdES signature in the signer's first
   signature field. The signature covers the stamps; earlier revisions are
   untouched, so previous signatures stay valid.
5. An immutable `<name>.signed.<round>.<claim>.pdf` is uploaded next to the
   original. A failed database finalization removes only that claim's
   uncommitted file. The evidence row always records time, appearance, and app
   certificate fingerprint. Client IP and a User-Agent truncated to 512
   characters are recorded only when
   `FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE=1`; both are null by default.
   An audit event is appended, then the next signer is notified or the
   envelope completes.
6. A successful public sign revokes that signer's bearer token. Decline and
   owner void revoke every public token for the stopped envelope.

For external signers, the mailed invitation token is intentionally not the
post-verification credential. A correct e-mail code atomically replaces it
with a fresh token returned only to the verifying browser, which immediately
replaces the old URL. OTP reservation is itself a compare-and-swap against the
current token, its expiry, the signer state, and the live envelope state, so a
request racing with link rotation or termination cannot publish a stale code.
All PDF delivery paths verify the recorded SHA-256 before returning bytes, not
only when the signing pass begins.

Manual invitation rotation is limited to the current notified task while it
is not claimed for signing. Later signers receive a fresh link when their turn
starts, so Filestead Sign never mails them an earlier reminder that the turn change
would immediately revoke. A signing pass already in progress likewise wins
over a racing reminder.

## Privacy data flow

```
Owner (NC session)
  | creates owner-only draft
  | adds display name + NC UID OR required external e-mail
  v
SQLite ------------------------------------------------------------+
  | workflow/contact rows (role-filtered API)                      |
  | token HASH + expiry + claim state (never signer API fields)    |
  +-----------------------------+----------------------------------+
                                | app e-mails and owner may copy bearer URL
                                v
External signer browser ---- AppAPI proxy ---- /s/<token> routes
  | sees assigned document         |               |
  | produces flat PNG/typed mark    |               +-- no-store
  | transient stroke data stays    |               +-- no-referrer
  | in browser memory               |               +-- no-index
  v                                v
Current PDF bytes ------------ filestead_sign signing pass
                                | optional IP + UA (max 512 chars) only when
                                | FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE=1
                                v
Owner's Nextcloud files <---- immutable signed PDF rounds
                                |
                                +---- SQLite evidence + audit event
                                +---- revoke token after terminal action

Potential copies outside the app boundary: invitation channel, clipboard,
browser history, proxy/access logs, Nextcloud trash/versions, and backups.
```

The cleartext token is not stored in the application database, but it
necessarily exists in the URL and HTTP request path. Infrastructure must
redact `/s/<token>` paths. Public privacy headers reduce caching, referrer,
and indexing exposure; they cannot erase upstream logs.

## Optional privacy-review flow

```text
Draft owner clicks "Datenschutz-Check"
  -> Filestead Sign verifies owner, draft state, and original PDF hash
  -> pypdf extracts the existing text layer in memory
  -> page texts cross only the private container network
  -> dsvgo-helper returns page/type/start/end/count/reason
  -> Filestead Sign validates an exact schema and rejects extra fields
  -> browser receives spans and counts, never source or normalized values
```

The helper is a separate internal container and has no published host port.
Neither side persists page text or review results. Filestead Sign does not run OCR:
image-only pages are explicitly reported as incomplete. The check is
owner-triggered and draft-only, has bounded page/text/response sizes, sends
`no-store`, and fails independently with 503. Uploading and signing continue
to work if the helper is absent. Results are review hints, not an automatic
correction, redaction, or compliance guarantee.

## Database schema (v8)

```
envelope   id, title, status draft|out|done|declined|void, created_by,
           retention_hold, timestamps
document   id, envelope_id, nc_file_id, original_path, signed_path,
           page_count, sha256_original, sha256_signed, page_sizes (JSON [[w,h],..])
signer     id, envelope_id, order_index, type nc_user|external, nc_uid, email,
           display_name, status pending|notified|signed|declined,
           token_hash, token_expires_at, claimed_at, claim_token
           -- external email nullable; token/claim fields never API output
field      id, document_id, signer_id, page (0-based), x, y, w, h  -- PDF points,
           origin BOTTOM-LEFT -- kind signature|initials|date|text|checkbox, required
signature  id, signer_id, signed_at, ip?, user_agent?, appearance, cert_fingerprint
audit_event id, envelope_id, actor, action, at, meta_json  -- append-only
retention_policy owner, draft_days, terminal_days, ledger_days, auto_purge,
                 delete_files, updated_at, last_run_at
retention_event id, owner, envelope_id, former status, trigger, result,
                file disposition/count, kept paths?, bounded error code, at
```

`retention_event` has no envelope foreign key by design: it is the
privacy-minimised proof that a purge was attempted and therefore survives
envelope cascade deletion. It never stores titles, contact data or document
content. If files are deliberately retained, `kept_paths` contains only the
locations required for later erasure. Managed files collapse to the envelope
folder so older immutable rounds remain reachable without individual
filenames; legacy locations outside that folder remain explicit. The
`ledger_days` cutoff applies only to entries without an active retained-file
pointer. A non-empty `kept_paths` entry survives age-based pruning.

External audit actors use the pseudonymous form `external-signer:<id>`, not
the e-mail or display name. Older databases may contain historical
events written by an earlier version; an upgrade does not rewrite audit
history.

Coordinate contract: the editor (pdf-elements) works in PDF points with a
top-left origin (1 CSS px = 1 pt at scale 1); conversion happens in the
frontend via the document's `page_sizes`. The DB and pyHanko share the
bottom-left convention, so stamping consumes stored values 1:1. Uploads are
therefore accepted only with normalized page geometry: `/UserUnit 1`, a
zero-origin `MediaBox`, matching `CropBox`, and no effective `/Rotate`.

## Filesystem layout (container)

```
/app/backend/         root-owned installed package + entry point
/app/frontend/dist/   root-owned built SPA (hashed bundle + loader + worker)
/data/filestead_sign.db    SQLite (WAL), private app-user storage
/data/ca/             app CA: ca.pem, ca_key.pem, signer.p12, passphrase
```

## Integration points that do NOT exist

- No Nextcloud database access: the ExApp owns its SQLite store.
- No Nextcloud shares: signers never receive file shares; all file I/O is
  owner-scoped through the API.
- No runtime dependency downloads: Java, PDFtk, CFSSL do not exist here.
- No third-party delivery provider: optional SMTP delivery stays within the
  operator-configured infrastructure and fails closed when not configured.
- No automated decision-making, profiling, analytics, or external signing
  service.
- No automatic redaction or OCR in the optional privacy check. It reports
  structured identifiers and checksum-supported OCR suspicions for human
  review only.
- No AES/QES or independent identity/time attestation: the app-level
  certificate supports integrity validation but does not establish a
  natural signer's identity. See GDPR.md.

## Trade-offs and known ceilings

- One active app-level signing certificate (D6): simple and offline, but not
  identity-bound and not an AES/QES. It is renewed under the unchanged app CA
  during the final 30 days of its validity so expired credentials cannot be
  used for new signatures. Material validation enforces CA/end-entity basic
  constraints, signing key usage, key identifiers, nested validity periods,
  and a strict allowlist for critical certificate extensions before the key
  can be used. The CA is not rotated automatically. PAdES B-B
  does not provide long-term validation after certificate expiry; PAdES B-LT
  remains a separate later stage. Do not infer a future AES design from the
  current CA.
- SQLite + in-memory rate limiter assume a single container instance
  (see SCALING.md).
- Sequential signing only; parallel order is a deliberate non-feature of v1.
- ONE document per envelope: the schema carries several, but upload rejects
  a second one (409) because only the first would ever be signed. Uploads are
  serialized per envelope within the single supported app process.
- The signing claim assumes a single container (see SCALING.md); it
  serializes threads in one process and, via SQLite, processes on the same
  database file.
- Draft envelopes are owner-only. Once sent, assigned internal signers can
  view the workflow; signer contact fields remain role-filtered.
- Public tokens are bearer credentials. Hashing at rest protects the
  database copy, not URLs, delivery channels, browsers, or infrastructure
  logs.
