# API

Base path through the Nextcloud proxy:
`/index.php/apps/app_api/proxy/filestead_sign`

Two authentication realms:

- `/api/v1/*` - Nextcloud session (browser) or AppAPI headers (see below).
  The acting NC user becomes the audit actor.
- `/s/<token>/*` - the URL token IS the credential (external signers).
  Rate-limited to 30 requests/minute per client. A successful sign or
  decline revokes the applicable public token; voiding revokes every public
  token for the envelope.

## AppAPI header authentication (scripts, smoke tests)

```powershell
$auth = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("admin:<APP_SECRET>"))
$h = @{ "AUTHORIZATION-APP-API" = $auth; "EX-APP-ID" = "filestead_sign"; "EX-APP-VERSION" = "<version>" }
Invoke-RestMethod -Uri "http://localhost:23000/api/v1/envelopes" -Headers $h
```

The user part of the base64 pair selects the acting Nextcloud user - this
is how the verify scripts act as different users without browser logins.

## Internal endpoints (/api/v1)

| Method | Path | Notes |
|---|---|---|
| GET | /envelopes | owned envelopes plus sent envelopes involving the caller; drafts are owner-only |
| POST | /envelopes | `{title}` -> 201 |
| PUT | /envelopes/{id}/retention-hold | owner-only `{enabled}`; held envelopes are excluded from retention preview and automation |
| GET | /envelopes/{id} | detail: documents (with fields), role-filtered signers; drafts are owner-only, otherwise 403 if not involved |
| GET | /envelopes/{id}/export | owner-only JSON manifest for access/portability work; includes whitelisted envelope, document, field, signer, signature-evidence and audit data, but no PDF bytes or token/claim secrets |
| POST | /envelopes/{id}/documents | multipart PDF, owner+draft only, ONE per envelope (409 on a second); at most 500 pages with normalized page geometry; stores to owner files, records page_sizes/sha256 |
| GET | /documents/{id}/content | current state (signed if present); `?original=true` for the original |
| POST | /documents/{id}/privacy-review | owner+draft only; checks the original PDF's embedded text through the private DSGVO helper and returns page-local spans/counts without values; no OCR, persistence, automatic correction, or redaction |
| PUT | /documents/{id}/fields | bulk replace, owner+draft; PDF points bottom-left, 0-based page |
| POST | /envelopes/{id}/signers | `{type, display_name, nc_uid?, email?, order_index}`, owner+draft; `nc_uid` is required for internal signers and one plain mailbox `email` for external signers; display names, comments, and multiple-recipient syntax are rejected |
| DELETE | /signers/{id} | owner+draft |
| POST | /envelopes/{id}/send | draft->out; validates every signer has a signature field; returns owner-only `external_links` containing cleartext bearer tokens |
| GET | /inbox | tasks where it is the caller's turn |
| POST | /signers/{id}/sign | `{appearance: drawn\|typed\|image, image_data? (base64 PNG), typed_name?, typed_style?}`; `typed_style` picks the handwriting face (`caveat`, `allura`, `kalam`; default `caveat`), applies to `typed` only, and is stored with the signature evidence. `timezone` is the signer's IANA zone and only decides which day a `date` field prints; only its shape is validated, an unknown zone falls back to the server default, and it is never stored |
| POST | /signers/{id}/decline | `{reason?}` - stops the envelope, notifies owner |
| POST | /envelopes/{id}/void | owner, out only |
| POST | /signers/{id}/link | owner; fresh link only for the current notified and unclaimed external task, invalidates the old token |
| POST | /validate | multipart PDF -> `{valid, signatures:[{field,intact,valid,trusted,bottom_line}]}` |
| GET | /retention | caller-owned policy, eligible preview, minimal deletion ledger and Nextcloud lifecycle notice |
| PUT | /retention/policy | `{draft_days, terminal_days, ledger_days, auto_purge, delete_files}`; 1..3650 days |
| POST | /retention/purge | confirmed deletion of selected currently eligible owner envelopes |

Retention is owner-scoped. Status `out` is never eligible. Automation is off
by default and runs only for explicitly saved policies. The purge endpoint
rechecks the current policy and eligibility under a database write lock. When file deletion is
enabled, Filestead Sign deletes the complete managed
`FilesteadSign/envelope-<id>/` folder through Nextcloud before deleting SQLite
metadata, so earlier immutable signing rounds are included. A failed file
operation keeps the database envelope for retry.

The deletion ledger survives envelope cascade deletion but deliberately stores
no title, signer, contact data, or document content. It records owner, numeric
envelope id, former status, trigger, result, file disposition/count, bounded
error code, and timestamp. When the owner explicitly keeps files, `kept_paths`
also records the minimum location needed for later erasure. Managed documents
collapse to the `FilesteadSign/envelope-<id>/` folder so all immutable signing
rounds remain reachable without retaining their filenames. Legacy paths outside
that managed folder remain explicit because no common safe deletion target can
be inferred. `kept_paths` is empty when file deletion was requested.
The configured `ledger_days` window prunes ordinary deletion results. Entries
with non-empty `kept_paths` are exempt because their locations remain active
erasure pointers for files that still exist outside the database lifecycle.

### Signer response fields

All signer responses contain only the workflow fields `id`, `envelope_id`,
`order_index`, `type`, `display_name`, and `status`. Contact fields are
role-scoped:

- the envelope owner can see configured `nc_uid` and optional `email`;
- an internal signer can see their own `nc_uid`, but not another signer's
  contact;
- a public external signer receives no contact fields.

Technical credentials and concurrency state (`token_hash`,
`token_expires_at`, `claimed_at`, and `claim_token`) are never signer API
fields.

The export response is an attachment with `Cache-Control: no-store`. It is a
controller tool, not an external self-service identity workflow. The owner
must still verify the requester, select data that belongs to that person,
include relevant PDF revisions separately, and consider other people's
rights.

## Public endpoints (/s/{token})

| Method | Path | Notes |
|---|---|---|
| GET | /s/{token} | standalone HTML page (loads the SPA) |
| GET | /s/{token}/data | minimal envelope/signer state, fields, `page_sizes`, `my_turn`; no contact or technical signer fields |
| GET | /s/{token}/content | current PDF while the token is valid |
| POST | /s/{token}/verification/request | atomically reserve and mail a six-digit one-time code for the current live signing token; token rotation or envelope termination wins over a stale request |
| POST | /s/{token}/verification/confirm | verify the code and exchange the invitation token for a verified signing token; the old URL is revoked |
| POST | /s/{token}/sign | same body as internal sign; success revokes this token |
| POST | /s/{token}/decline | `{reason?}`; success stops the envelope and revokes its public tokens |

The token is a bearer credential. Only its SHA-256 hash is stored in SQLite,
but the cleartext token necessarily exists in the owner response, public URL,
clipboard/delivery channel, HTTP request path, and potentially browser,
proxy, or access logs. Do not log or disclose public paths.

All `/s/*` responses, including errors, carry privacy headers:

- `Cache-Control: no-store`
- `Pragma: no-cache`
- `Referrer-Policy: no-referrer`
- `X-Robots-Tag: noindex, nofollow, noarchive`
- `X-Content-Type-Options: nosniff`

## Error codes

| Code | Meaning |
|---|---|
| 403 | not involved / not your task / not the owner |
| 404 | unknown id or unknown/revoked signing link |
| 409 | wrong state: not draft, not out, already signed, not your turn (signing AND declining), signing already in progress, envelope already has a document, document changed outside Filestead Sign |
| 410 | signing link expired |
| 413 | PDF > 50 MB, PDF multipart body > 51 MB, signature image > 2 MB, signing JSON > 4 MB, another public mutation body > 64 KB, or another internal JSON mutation > 1 MB |
| 415 | not a PDF / unreadable PDF / signature image not PNG |
| 422 | validation: missing signer fields/contact, unknown signer_id, page out of range, PDF page count/geometry/dimensions, or privacy-review text limits/unreadable text layer |
| 429 | public rate limit (30/min per client) |
| 503 | the optional private DSGVO helper is unavailable or returns an invalid contract |

## Limits

- PDF upload: 50 MB and 500 pages, magic-byte checked and parsed by pypdf
  before acceptance. Each page must use `/UserUnit 1`, a zero-origin
  `MediaBox`, an identical `CropBox`, no effective `/Rotate`, and an area of
  at most 40,000,000 square PDF points. Other geometry is rejected until the
  viewer-to-PDF transform is implemented safely.
- Signature image: 2 MB, PNG only.
- Request body: 51 MB for PDF multipart uploads (50 MB file plus bounded
  framing), 4 MB for signing JSON, 64 KB for other public JSON mutations, and
  1 MB for other internal JSON mutations, enforced while streaming even
  without `Content-Length`. Field replacement accepts at most 1,000 fields.
- Retention policy: 1..3650 days per state group, at most 500 selected ids per
  manual purge request.
- External token: 256-bit random, SHA-256-hashed at rest, TTL 14 days;
  rotation, sign, decline, or void can invalidate it earlier.
- Public routes: 30 requests/minute per client and a 300/minute global normal
  budget. A bounded 30-request fairness burst can still admit light clients
  after heavy clients fill the normal budget; the hard bound is 330/minute
  (the per-client key uses the direct peer unless trusted forwarded headers
  are explicitly enabled; the global ceiling remains the second bound).

## Client evidence

`FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE=0` is the default. Signature rows still
record signing time, appearance, and certificate fingerprint, but client IP
and User-Agent remain null. Public rate limiting may still process a client
address transiently in memory, and infrastructure logs remain independent.

With `FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE=1`, the signature row also stores the
client IP and a User-Agent truncated to 512 characters. Set
`FILESTEAD_SIGN_TRUST_FORWARDED_FOR=1` only when the ExApp is reachable exclusively
through a trusted proxy that overwrites `X-Forwarded-For`.

## Integrity guarantees

- Before every signing pass the document's SHA-256 is compared against the
  recorded hash (`sha256_signed` once signed, else `sha256_original`).
  A document replaced in the owner's Nextcloud files is refused with 409
  instead of silently inheriting the previous signers' records.
- Every internal, public signing, and receipt PDF delivery compares the bytes
  with the recorded hash before returning them. Direct Nextcloud edits are
  therefore rejected with 409 before a signer can review or download them;
  missing integrity metadata also fails closed.
- A signing task is claimed atomically; a second parallel request for the
  same signer gets 409 "signing already in progress". `signature.signer_id`
  is additionally unique at storage level.
- Verification-code requests reserve the cooldown window atomically, so a
  concurrent request cannot replace a code that was already sent. Confirmation
  and failed-attempt updates are bound to the exact reserved code, so stale
  requests cannot verify or exhaust a newer code.
- Successful verification atomically exchanges the invitation token for a
  fresh verified token. Possession of the original forwarded URL is no longer
  sufficient after another browser completes the e-mail check.
- Sending compares the current Nextcloud PDF with its recorded SHA-256 before
  issuing invitations. The draft-to-out transition, signing-link rotations,
  and terminal transitions use conditional database updates so stale requests
  cannot overwrite newer workflow state.
- Document content endpoints and all public signing responses send
  `Cache-Control: no-store`. A document changes as signers sign, and public
  metadata is token-bound; neither belongs in browser or intermediary caches.
