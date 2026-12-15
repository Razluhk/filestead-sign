# Changelog

All notable changes to Filestead Sign are listed here, newest first.

## 0.3.22 - 2026-08-18

### Fixed

- An envelope that still contains a signature field assigned to no signer is now
  refused when it is sent.

## 0.3.21 - 2026-08-18

### Fixed

- A typed signature now requires an explicitly entered name. A request without a name
  is refused.

## 0.3.20 - 2026-08-18

### Fixed

- A signature image must now show a visible mark on the white page. An opaque white
  scan or a fully transparent drawing used to pass and could complete a signing task
  without a visible signature.

### Security

- PDF.js was raised from 5.6.205 to 6.2.108 and is now pinned as its own package, so
  it can be updated on its own when PDF.js publishes a security release.
- A test makes sure the older bundled PDF.js cannot return unnoticed and that the
  viewer and its worker run the same version.

## 0.3.19 - 2026-08-11

### Added

- First public version: a self-hosted e-signature app for Nextcloud, packaged as an
  ExApp over AppAPI.
- Upload or pick a PDF and place signature fields by drag and drop.
- Internal (Nextcloud) signers and external signers, who use a tokenized page and need
  no account.
- PAdES signatures, written back next to the original document.
- Everything ships inside the container image, with no downloads at runtime.
