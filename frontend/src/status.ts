// German labels for envelope and signer statuses (the backend keeps the
// canonical English enum; the UI stamps the official-language wording).

export const ENVELOPE_STATUS: Record<string, string> = {
  draft: 'Entwurf',
  out: 'Im Umlauf',
  done: 'Abgeschlossen',
  declined: 'Abgelehnt',
  void: 'Zurückgezogen',
}

export const SIGNER_STATUS: Record<string, string> = {
  pending: 'Wartet',
  notified: 'An der Reihe',
  signed: 'Unterschrieben',
  declined: 'Abgelehnt',
}

export function envelopeStatusLabel(s: string): string {
  return ENVELOPE_STATUS[s] ?? s
}

export function signerStatusLabel(s: string): string {
  return SIGNER_STATUS[s] ?? s
}
