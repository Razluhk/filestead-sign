# Testing

Filestead Sign has unit, API, signing-core, frontend, and live integration tests. The
German document corpus and Stage 2 compatibility tests add reproducible coverage
for common document shapes, PDF structures, rendered output, synthetic OCR
layers, pre-existing signatures, and formal PDF/A verification. They use
generated documents only, so the suite can run locally without processing
personal, customer, or employer data.

## Quick run

From the repository root:

```powershell
Push-Location backend
..\.venv\Scripts\python -m pytest -p no:cacheprovider `
  tests/test_german_document_corpus.py `
  tests/test_pdf_technical_profiles.py `
  tests/test_visual_ocr_profiles.py `
  tests/test_foreign_signature_compatibility.py `
  tests/test_pdfa_verifier_script.py
Pop-Location
```

These five modules are the corpus selection, currently 50 pytest cases. The
veraPDF wrapper tests use
local simulated subprocess reports. They do not require Java or an installed
veraPDF distribution; the optional formal gate is documented separately below.

Create the development environment first if the virtual environment is missing:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -e "backend[dev]"
```

The complete backend suite remains:

```powershell
Push-Location backend
..\.venv\Scripts\python -m pytest -p no:cacheprovider
Pop-Location
```

The backend suite also covers the optional DSGVO helper bridge:

- bounded, page-preserving extraction of existing PDF text;
- exact span-only response validation and rejection of unknown/value fields;
- owner-only and draft-only API authorization;
- safe 503 behaviour without blocking the signing workflow;
- explicit incompleteness for image-only pages.

The helper repository has its own API contract tests. A deployed smoke test
must use a freshly generated synthetic PDF and must not inspect existing
documents on a test station.

Request-body middleware tests stream chunked payloads directly through the
ASGI boundary. They verify that document-upload and validation multipart bodies
are rejected before application parsing once their total framing exceeds the
51 MB transport allowance.

## What the suites cannot reach

No test process here drives a browser against a deployed instance. The
embedded UI mount, AppAPI proxying, PDF rendering in a real viewer, the
session-less public page, and the mail round trip are only provable on a
running deployment, by hand, following section 5 of
[INSTALL.md](INSTALL.md). Treat that walkthrough as part of the gate for any
change to the bundle pipeline, the route table, or the public flow.

## German document matrix

The corpus contains 13 synthetic German-language fixtures with 24 pages in
total. Names, addresses, identifiers, amounts, account references, dates, and
signatures are invented test values.

| Fixture | Layout or workflow characteristic |
|---|---|
| Employment agreement | Three-page clauses, umlauts, and signature lines |
| Service agreement | Two pages with a milestone table and signature lines |
| Non-disclosure agreement | Dense two-page German text and signature lines |
| Power of attorney | One-page form, checkboxes, and signature lines |
| Data processing agreement | Three pages of privacy clauses, form sections, and checkboxes |
| Invoice | One-page table with numeric content and umlauts |
| Rental agreement | Three-page clauses, a table, and signature lines |
| Purchase agreement | Two pages with a landscape annex and signature lines |
| Administrative notice | Two-page formal notice with dense German text |
| SEPA mandate | One-page form with checkboxes and placeholder bank data |
| Privacy information | Dense two-page informational text with GDPR-related sections |
| Acceptance report | One-page table, checkboxes, and signature lines |
| Cancellation information | One-page consumer information with a compact form section |

The corpus tests verify each fixture's page count, title, deterministic output,
and privacy-safe placeholders. Every document then passes through the in-process
API workflow: create envelope, upload and byte-check the original, assign fields,
send, sign, download, and validate. Documents with signature lines use two
ordered signers and two incremental signing rounds; the remaining fixtures use
one signer. The signed result must retain page geometry, extractable source text,
document title, and every earlier signature. These are regression fixtures for
PDF handling, not legal templates for production use.

## Technical PDF matrix

The technical-profile tests generate PDFs locally and cover:

| Profile | Checked invariant |
|---|---|
| Rotated A4 page | Direct signing-core preservation is characterized; the production upload rejects rotated pages before storage |
| Landscape A4 | Landscape dimensions survive |
| Mixed page sizes | A4, landscape A5, and Letter page boxes survive |
| Image-only page | The source has no text layer and its image resources remain |
| Existing AcroForm | Existing field name and value survive |
| German characters and metadata | Umlauts, `ß`, and document metadata survive |
| Larger multi-page document | Page count and relevant size invariants survive |
| Generated PDF/A-2b | Identification metadata survives; visible stamps use static PNG appearances without an unembedded Courier font |
| Encrypted PDF | Upload is rejected before any file is stored |
| Truncated PDF | Upload is rejected before any file is stored |

Supported profiles are signed through the signing core and validated with
`validate_document`. The suite checks Filestead Sign's result and selected structural
invariants before and after signing. Unsupported encrypted and damaged inputs
must fail closed at the API boundary. The in-process PDF/A test preserves
identification metadata and verifies that the visible stamp appearance does not
introduce a PDF font resource. Formal conformance is checked by the separate
veraPDF gate.

## Stage 2 compatibility matrix

| Area | Checked invariant |
|---|---|
| PDFium visual regression | A4 portrait and landscape render identically outside the assigned rectangle; strict expected-failure tests pin the unresolved placement transform for 90/180/270-degree pages |
| Searchable scan | A generated scan image, its invisible synthetic text layer, extracted text, and rendering survive signing |
| Independent prior signature | A signature created with an independent local CA remains byte-for-byte covered, intact, valid, and trusted by its own root after Filestead Sign appends a second revision |
| Filestead Sign signature | The appended Filestead Sign signature remains intact, valid, and trusted by the Filestead Sign test root |
| Certificate lifecycle | An expired app signer is atomically renewed under the unchanged CA before use; expired CA and invalid CA/signer role, key-usage, identifier, validity, or critical-extension profiles fail closed without replacement |
| veraPDF wrapper | Direct Java invocation for Windows launchers, bounded execution, XML parsing, distinct result codes, and fail-closed handling of missing tools or inconsistent reports |

Rendering uses the pinned `pypdfium2==5.12.1` package. Rotated-page placement
tests intentionally remain strict expected failures as a future implementation
contract; the API guard prevents those files from entering a production
workflow. Other visual regressions assert zero changed pixels outside the field
rectangle against that renderer, not against every PDF viewer. The searchable scan fixture is generated with an
invisible text layer. It verifies preservation of existing OCR output; it does
not run or evaluate an OCR recognition engine.

The independent-signature test uses locally generated keys and certificates and
does not use Filestead Sign product code to create the first signature. This exercises
incremental-update compatibility and separate trust roots without committing
private keys or relying on a real third-party certificate.

The OTP-secret concurrency regression pauses the first writer after exclusive
file creation but before writing the secret. A parallel threadpool request must
wait and then receive the same complete 32-byte secret, never observe a partial
file or replace the first request's HMAC key.

Mailbox regressions pass every configured sender and external recipient through
Python's single-address parser. Strings that the message layer would split into
multiple SMTP recipients, as well as display-name and comment syntax, must fail
at signer creation and again at the delivery boundary.

OTP reservation regressions rotate the public token and terminate the envelope
after a request has captured its original state. Neither stale request may
store a verification hash or create a cooldown for the replacement link; an
unchanged credential still permits only one reservation in the cooldown window.

Invitation lifecycle regressions prove that an owner cannot mail a replacement
link for a later signer or for a task already claimed by a signing pass. The
current idle external task can still rotate its link, invalidating the prior
credential and requiring fresh e-mail verification.

Retention regressions cover both file dispositions across immutable signing
rounds. File deletion targets the complete managed envelope folder. When files
are deliberately kept, the durable ledger records that same folder instead of
only the original and latest database paths, so unreferenced older rounds
remain reachable for a later erasure request.

Ledger-expiry coverage distinguishes ordinary audit results from active
retained-file pointers. Old ordinary entries are pruned at `ledger_days`, while
an old non-empty `kept_paths` entry survives so its remaining files cannot
become operationally orphaned.

## Optional formal PDF/A-2b gate

`scripts/verify_pdfa_conformance.py` runs an installed veraPDF CLI against one
signed PDF and emits one JSON result on stdout. The command is resolved in this
order:

1. `--verapdf`
2. `VERAPDF_CMD`
3. `verapdf` or `verapdf.bat` on `PATH`

Examples from the repository root:

```powershell
$env:VERAPDF_CMD = "C:\Tools\veraPDF\verapdf.bat"
.venv\Scripts\python scripts\verify_pdfa_conformance.py .\artifacts\signed-pdfa.pdf
```

```powershell
.venv\Scripts\python scripts\verify_pdfa_conformance.py `
  .\artifacts\signed-pdfa.pdf `
  --verapdf "C:\Tools\veraPDF\verapdf.bat"
```

The verifier explicitly selects the built-in PDF/A-2b profile and returns:

| Exit code | Meaning |
|---:|---|
| `0` | The report is valid and the PDF is compliant |
| `1` | The report is valid and the PDF is non-compliant |
| `2` | Input, tool invocation, or report error; the gate fails closed |

On Windows, a configured `.bat` or `.cmd` launcher is not executed through the
command shell. The wrapper resolves its sibling `bin/cli-*.jar` and invokes it
directly with Java. Validation is limited to 120 seconds, 1,000 failed checks,
20 displayed failures per rule, and a 10-million-character report.

Actual runs with veraPDF 1.30.2 confirmed both the transparent typed-signature
path (144 rules, 581 checks) and a broader sample containing an image signature,
a second signature field, date, initials, text, and checkbox fields (144 rules,
1,230 checks). Both completed with zero failed rules or checks.

The external verifier is intentionally not downloaded or installed by the test
suite. Installation and CLI usage should follow the official sources:

- [veraPDF 1.30 downloads](https://software.verapdf.org/rel/1.30/)
- [veraPDF CLI quick start](https://docs.verapdf.org/cli/)
- [veraPDF validation profiles and `-f`](https://docs.verapdf.org/cli/validation/)
- [veraPDF validation model](https://docs.verapdf.org/validation/)
- [pypdfium2 rendering documentation](https://pypdfium2.readthedocs.io/en/stable/readme.html)

## Data protection rules

- Use only generated or deliberately sanitized fixtures.
- Never copy real contracts, official notices, invoices, signatures, account
  details, customer records, or employer documents into the repository.
- Never add real names, addresses, email addresses, identifiers, bank details,
  wallet addresses, credentials, or private keys.
- Keep fixtures deterministic and self-contained. Tests must not call external
  services or download sample documents.
- Do not commit generated signed output unless a test explicitly requires a
  reviewed, synthetic golden file. Prefer temporary directories.
- Treat a failed fixture as technical test output, not as evidence about the
  legal validity of the underlying document type.

## Coverage boundaries

The corpus demonstrates that the tested synthetic PDFs can pass through the
implemented Filestead Sign signing and validation paths while selected PDF properties
remain intact. It deliberately does **not** claim:

- legal review, legal validity, or suitability of any document or signature;
- qualification or certification as an advanced electronic signature (AES) or
  qualified electronic signature (QES);
- proof of a natural signer's identity;
- exhaustive PDF or PDF/A standards conformance beyond the tested synthetic
  PDF/A-2b samples;
- compatibility with every PDF producer, malformed file, encryption scheme,
  accessibility structure, or archival profile;
- OCR recognition quality; the OCR fixture contains a generated text layer;
- visual equivalence across viewers; rendering is pinned to PDFium 5.12.1;
- compatibility with real external certificate chains or qualified third-party
  signatures; the foreign signature and trust root are generated locally;
- production end-to-end coverage of arbitrary Nextcloud storage backends,
  notification transports, trash/version expiry, or backup restoration;
- anything that needs a real browser against a deployed instance: AppAPI
  proxying, rendering, retention hold/preview/manual purge, active-folder
  deletion, SMTP verification, and the signing lifecycle end to end. Those
  are covered by the manual walkthrough in section 5 of
  [INSTALL.md](INSTALL.md), not by this suite.
