# Data protection and GDPR operator guide

Filestead Sign processes documents and signer data inside an operator-controlled
Nextcloud deployment. It does not send those data to an analytics provider,
cloud signing service, or other third-party service. It does send a document
to the browsers of the people who are allowed to sign it.

This document describes the product's actual data flows and the decisions an
operator must make. It is not legal advice and does not make a deployment
GDPR-compliant by itself.

## Roles and responsibility

Filestead Sign is software, not a controller or processor in its own right. The
organisation that determines why and how documents are signed will normally
be the controller. A hosting or administration provider may be a processor,
or may have another role, depending on the real arrangement. The operator
must document the applicable roles and, where required, the Article 28 terms.

Self-hosting does not remove the need for a lawful basis, transparent
information, access control, retention rules, backups, security measures, and
a process for data-subject requests.

## Data inventory

| Data | Purpose and source | Storage | Who can access it |
|---|---|---|---|
| Envelope title, owner Nextcloud UID, status, timestamps | Workflow state; entered by the owner or supplied by Nextcloud | SQLite | The owner; assigned internal signers only after the envelope is sent |
| PDF and immutable signed revisions | Document review, signing, and integrity validation; uploaded by the owner and extended during signing | Owner's Nextcloud files under `FilesteadSign/envelope-<id>/` | Owner; assigned internal signers after send; the current external signer while their bearer link is valid |
| Signer display name | Identify the intended signing task; supplied by the owner | SQLite and visible signing context | Owner, that signer, and where needed the document recipients through the signed PDF |
| Nextcloud UID | Route an internal task; supplied by the owner/Nextcloud | SQLite | Owner and the matching internal signer; hidden from other signers |
| External e-mail address | Deliver invitations, verification codes, reminders, and completion links; supplied by the owner and required for external signers | SQLite and SMTP message envelope | Owner and configured SMTP infrastructure; the public route returns only a masked form and the address is not written to the external audit actor |
| Drawn, typed, or uploaded appearance | Place the signer's chosen visible mark in the PDF; supplied directly by the signer | Permanently embedded in signed PDF revisions | People who can access those revisions, including later signers in a sequential workflow |
| Signature record | Record signing time, appearance type, and app-certificate fingerprint | SQLite | Not exposed by the normal envelope-detail response; included in the owner-only export manifest |
| Client IP and User-Agent (truncated to 512 characters) | Optional additional evidence, disabled by default | Nullable columns in SQLite | Not exposed by the normal envelope-detail or public response |
| Audit event | Record actor, action, time, and limited event metadata; optional decline reason comes from the signer | SQLite | Not exposed by the normal envelope-detail or public response |
| External link hash, expiry, and signing-claim state | Authorise one public task and coordinate concurrent signing | SQLite | Internal implementation only, never an API response |
| Cleartext external token | Bearer credential returned to the owner and delivered by Filestead Sign e-mail | URL, owner response/clipboard, SMTP message, HTTP request path, and potentially mail/browser/proxy/access logs | Anyone who obtains the link until it expires, is rotated, or is revoked |
| App CA and signing key | Apply and validate the app-level PDF signature | `/data/ca/` | Container/operator only; the certificate identifies the application, not a natural signer |
| Optional privacy-review page text | Owner-triggered check for supported structured identifiers and checksum-supported OCR suspicions | Transient process memory in Filestead Sign and the private `dsvgo-helper`; neither service persists it | Draft owner receives only type/page/span/count/reason, not source or normalized values |

Technical signer fields such as `token_hash`, `token_expires_at`,
`claimed_at`, and `claim_token` are never returned as signer API fields.
Signer contact fields are role-scoped: the owner can see all configured
contacts, an internal signer can see only their own contact, and other
signers cannot see them. Draft envelopes are visible only to their owner.

### Browser-local and transient processing

The drawing component temporarily handles stroke timing and pointer pressure
in browser memory to render a line. Filestead Sign submits only the resulting flat
PNG, not the stroke-point series. Typed names, selected image data, decline
reasons, and drawing state are cleared from the public component after a
successful sign or decline action. A browser, operating system, screenshot,
or extension can still create copies outside Filestead Sign's control.

The backend downloads PDF bytes into memory for a signing pass. The app does
not keep a separate document cache on disk, but Nextcloud, reverse proxies,
browsers, backups, and logs have their own storage behaviour.

When a draft owner starts the optional privacy check, Filestead Sign extracts only
the PDF's existing text layer and sends the bounded page texts to the
operator-controlled helper on the private container network. Access logging is
disabled in the helper, API responses use `no-store`, and the helper returns
only page-local spans, types, counts, and review reasons. Image-only pages are
not OCR-processed and are reported as incomplete. The result must not be
treated as proof that a document is free of personal data or safe to publish.
Names, free-form addresses, unsupported identifiers, and content inside images
can remain undetected.

## Optional client evidence

`FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE=0` is the privacy-preserving default.
With that default, the signature row contains no client IP or User-Agent.
Public rate limiting still uses a client-address key transiently in memory.
Infrastructure logs may independently record request metadata.

Set `FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE=1` only after the controller has
documented necessity, purpose, lawful basis, access, and retention. Opt-in
captures the client IP and a User-Agent truncated to 512 characters. If
`FILESTEAD_SIGN_TRUST_FORWARDED_FOR=1` is also set, the deployment must guarantee
that a trusted proxy overwrites `X-Forwarded-For`; otherwise clients can
forge the recorded address.

## External bearer links

Only a SHA-256 hash and an expiry are stored in SQLite. The cleartext token
nevertheless exists in the URL returned to the owner, the clipboard or
message used to deliver it, every request path made with it, and potentially
browser history and infrastructure logs. Treat the entire URL like a
password:

- deliver it only to the intended signer over an appropriate channel;
- require HTTPS and do not expose the ExApp port directly;
- redact `/s/<token>` paths in Nextcloud, reverse-proxy, container, support,
  and monitoring logs;
- do not place the URL in tickets, analytics, screenshots, or referrer-bearing
  links;
- rotate the link if disclosure is suspected.

A token is revoked when its signer signs, when the envelope is declined, or
when the owner voids the envelope. Rotation invalidates the previous token.
Expiry is a maximum lifetime, not a retention rule for the underlying
document.

Public responses use `Cache-Control: no-store`, `Pragma: no-cache`,
`Referrer-Policy: no-referrer`, and an `X-Robots-Tag` that prohibits indexing
and archiving. These controls reduce browser/cache/referrer exposure; they do
not remove tokens already written to upstream access logs.

## Signing is not GDPR consent

The button `Dokument elektronisch unterschreiben` records the person's intention to
apply an electronic signature to the document. It does not, by itself,
constitute consent to every processing operation described above. The
controller must select and document the appropriate Article 6 lawful basis
for each purpose. If the controller relies on consent for a separate purpose,
that consent needs its own informed, specific, freely given, unambiguous, and
withdrawable mechanism.

Declining is available independently of signing. A decline reason is optional
and becomes audit metadata when supplied; operators should avoid asking for
it unless they need it and should warn users not to enter unnecessary
sensitive information.

## Articles 13 and 14 operator checklist

The owner normally enters an external signer's display name and required
e-mail before the signer visits Filestead Sign. That is indirect collection and
can trigger Article 14. The signature appearance and optional client evidence
are obtained directly from the signer and can trigger Article 13. Before
production use, provide a concise first layer and an accessible full notice
covering at least:

- controller identity and contact details;
- data-protection officer contact, where applicable;
- each purpose and lawful basis, plus legitimate interests when Article
  6(1)(f) is used;
- data categories and their source for indirectly obtained data;
- recipients or recipient categories, including the owner and later
  participants who receive signed PDF revisions;
- any international transfer and safeguards;
- the retention period or, where a fixed period is not possible, objective
  criteria used to determine it;
- rights of access, rectification, erasure, restriction, objection, and
  portability where applicable;
- the right to withdraw consent where consent is actually the basis;
- the right to complain to a supervisory authority;
- whether providing data is contractual/statutory and the consequences of
  not providing it;
- that Filestead Sign performs no automated decision-making or profiling.

Provide Article 14 information within its applicable timing rules, commonly
no later than the first communication with the external signer. Do not assume
that a link alone contains the operator-specific notice: Filestead Sign has no
built-in controller identity, DPO contact, or lawful-basis configuration.

## Retention and deletion

Filestead Sign does not invent a universal contract-retention period. Each owner
can configure separate periods for drafts and terminal states
(`done`, `declined`, `void`). Automation is opt-in and disabled by default.
The controller must still choose the periods based on purpose,
limitation/recordkeeping duties, contractual requirements and applicable law.
At minimum, distinguish:

- abandoned drafts;
- expired, declined, and void envelopes;
- completed documents and their evidence;
- optional contact details and client evidence;
- application, proxy, and security logs;
- Nextcloud trash, versions, snapshots, and backups.

An owner can set an envelope-level **retention hold**. Held envelopes are
excluded from both the preview and automatic runs until the owner releases the
hold. Envelopes in status `out` are never retention candidates.

Every run first exposes the currently eligible preview. Manual deletion needs
an explicit confirmation and selected ids. Automatic runs recheck the same
eligibility under a SQLite write lock before touching files. A minimal
`retention_event` ledger survives deletion but stores no title, signer, contact
or document content. When files are deliberately retained, it stores the
minimum location needed to reach them for a later erasure request. Managed
documents collapse to their `FilesteadSign/envelope-<id>/` folder so every
immutable signing round remains reachable without keeping individual
filenames; legacy locations outside that folder remain explicit. The ledger's
own retention period is configurable and expired ordinary entries are pruned
on every retention run. Entries with retained file locations are exempt from
that age cutoff: deleting their last pointer while the files continue to exist
would make a later erasure request incomplete.

An envelope can have the original plus immutable
`<name>.signed.<round>.<claim>.pdf` revisions. Deleting only the currently referenced
PDF would not remove older rounds, so Filestead Sign submits the complete managed
`FilesteadSign/envelope-<id>/` folder to Nextcloud deletion. Nextcloud may move it
to trash and may retain versions. Backups retain deleted data until their own
rotation completes and must not silently repopulate erased active data during
a restore. The UI states this boundary explicitly; a green Filestead Sign deletion
event is not a claim that operator-managed trash, versions, snapshots or
backups have expired.

The owner-only `GET /api/v1/envelopes/<id>/export` endpoint uses
`build_envelope_export()` to assemble a whitelisted JSON database manifest
without token or claim secrets. It contains envelope, document, field,
signer, signature-evidence, and audit records. It does not include PDF bytes,
does not verify an external requester's identity, and does not decide which
third-party records may be disclosed. There is no external self-service
export. The owner workflow coordinates the active Filestead Sign database row and
managed Nextcloud folder, but a complete operator procedure
requires:

1. identify the envelope and all relevant signer/audit/signature rows;
2. determine whether a right is limited by an applicable retention duty or
   the rights of other people, and record that decision;
3. export the applicable database records and all relevant PDF revisions for
   an access request;
4. for an approved erasure, use the retention preview and confirmed purge to
   remove the envelope database row and complete managed Nextcloud folder;
5. handle Nextcloud trash/versions and document backup expiry according to the
   operator's policy;
6. verify both stores and record completion without copying the erased data
   into a new support log.

Direct SQLite changes are an operator maintenance action, not a public API.
Stop or quiesce the app, back up the database, use a tested transaction, and
verify cascading foreign keys before changing production data.

## Data-subject requests and limits

- **Access:** the signed PDF and envelope-detail endpoint are not a complete
  export. The owner-only export manifest adds database evidence and audit
  data, but the operator must verify the requester, select the applicable
  records, and add relevant PDF revisions without disclosing other people's
  data.
- **Rectification:** signer data can be changed only while the envelope is a
  draft through the current UI/API. After signing, correction must preserve
  evidence integrity and may require a replacement workflow plus an
  explanatory record.
- **Erasure:** assess Article 17 exceptions and other people's rights. If
  erasure is approved, use the coordinated procedure above.
- **Restriction and objection:** Filestead Sign has no self-service state for
  these requests. The operator must prevent further workflow use and record
  the handling decision.
- **Portability:** assess applicability. The owner-only JSON manifest is a
  machine-readable building block, not a determination that every contained
  record may be transferred to a requester.

External signers have no authenticated self-service portal after their bearer
token is revoked. The privacy notice must therefore give them an operator
contact for requests.

## Electronic-signature scope

Filestead Sign places a visible signer-selected appearance in the PDF and applies
a PAdES signature with one application-level certificate. This supports
document-integrity validation against the operator's app CA. The certificate
does not establish the natural signer's identity, and Filestead Sign does not
provide a qualified certificate, qualified signature-creation device,
qualified trust service provider, or qualified electronic time stamp.

Do not describe Filestead Sign as providing an advanced electronic signature
(AES) or qualified electronic signature (QES). “Simple electronic signature”
is a useful product description, not a separately defined eIDAS assurance
tier. Under eIDAS, an electronic signature cannot be denied legal effect
solely because it is electronic, while only a QES is expressly equivalent to
a handwritten signature. Whether this product is suitable depends on the
document, evidence needs, parties, and applicable form requirements. Obtain
qualified legal advice for the intended use case.

## Official references

- [GDPR, Regulation (EU) 2016/679](https://eur-lex.europa.eu/eli/reg/2016/679/oj),
  especially Articles 5, 6, 12-21, 25, 28, 30, and 32
- [eIDAS, consolidated Regulation (EU) No 910/2014](https://eur-lex.europa.eu/eli/reg/2014/910/2024-10-18/eng),
  especially Articles 3, 25, and 26
- [EDPB-endorsed Guidelines on transparency under Regulation
  2016/679](https://www.edpb.europa.eu/documents/guideline/article-29-working-party-guidelines-on-transparency-under-regulation-2016679_en)
- [EDPB Guidelines 05/2020 on
  consent](https://www.edpb.europa.eu/documents/guideline/guidelines-052020-on-consent-under-regulation-2016679_en)
