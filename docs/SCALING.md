# Scaling

## Single-server limits (the design point)

Filestead Sign v0.3 assumes ONE app container. Two components hard-code that
assumption:

- SQLite (WAL) in `/data` - concurrent writers across containers would
  corrupt the turn logic. The signing claim
  (`signer.claimed_at`, conditional UPDATE) serializes parallel signing
  requests within one database file; a second container on a SHARED file
  would still be covered by the claim, but bind-mounted WAL across hosts is
  not safe (see INSTALL.md).
- The public rate limiter is in-memory per process: with several instances
  each enforces its own share of the limit. One process permits 30 requests
  per client, a global normal budget of 300, and a bounded fairness burst up
  to 330 requests per minute.
- Draft mutation locks are in-memory per process. They serialize document,
  signer, and field changes with the send transition in the supported
  deployment. Database compare-and-swap guards still reject stale sends,
  link rotations, OTP confirmations, and signing finalization.
- First-use OTP-secret generation is also serialized in memory. This prevents
  parallel threadpool requests from reading the exclusively created file before
  its 32-byte secret has been written. Multiple app processes are unsupported.

For the intended audience (an internal company Nextcloud, tens of
envelopes per day) this is deliberately sufficient.

## Resource footprint per operation

- Signing pass: the whole PDF is held in memory twice (download + signed
  output) plus pyHanko working set. A 50 MB PDF peaks around 200-300 MB.
  RSA-3072 signing itself is ~100 ms; total pass time is dominated by
  file transfer to/from Nextcloud.
- First-ever signing generates the CA (two RSA-3072 keys, a few seconds).
- Rendering happens client-side (pdf.js) - the backend never rasterizes.

Suggested container limits: 1 GB RAM, 1 CPU. The upload cap (50 MB) is the
lever if memory is tight.

## Monitoring

- `GET /heartbeat` (no auth) - liveness.
- AppAPI shows the app state in Admin settings.
- Audit trail (`audit_event`) is append-only; envelope throughput =
  `envelope.sent` events per day.

## Degradation options

- Lower `MAX_PDF_BYTES` (api/__init__.py) for memory-constrained hosts.
- Raise/lower `RATE_LIMIT_PER_MINUTE` (api/public.py) for the public
  namespace.

## Horizontal scaling (only if ever needed)

Would require: Postgres instead of SQLite (the db layer is isolated in
`filestead_sign/db/`, migration is mechanical), a shared rate-limit store
(Redis), and sticky or stateless file caching. None of this is planned;
revisit only if envelope volume grows by orders of magnitude.

## Realistic ceiling as a number

One container comfortably handles ~1000 signing passes/day of typical
(<5 MB) documents; the practical bottleneck before that is organizational
(people signing), not technical.
