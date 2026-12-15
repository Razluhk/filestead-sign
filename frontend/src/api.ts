// API client for the Filestead Sign backend, reached through the AppAPI proxy.

export const PROXY_BASE = '/index.php/apps/app_api/proxy/filestead_sign'
export const API_BASE = `${PROXY_BASE}/api/v1`

export interface Envelope {
  id: number
  title: string
  status: string
  created_by: string
  created_at: string
  retention_hold?: boolean | number
}

export interface FieldRow {
  id?: number
  page: number
  x: number
  y: number
  w: number
  h: number
  kind: string
  signer_id: number | null
  required?: boolean | number
}

export interface Signer {
  id: number
  envelope_id: number
  order_index: number
  type: 'nc_user' | 'external'
  nc_uid?: string | null
  email?: string | null
  display_name: string
  status: string
  delivery?: {
    email_verified_at: string | null
    invite_sent_at: string | null
    reminder_sent_at: string | null
    completion_sent_at: string | null
    last_mail_kind: string | null
    last_mail_status: 'sent' | 'failed' | 'disabled' | null
    last_mail_at: string | null
  }
}

export interface DocumentRow {
  id: number
  envelope_id: number
  original_path: string
  page_count: number
  page_sizes: [number, number][] | null
  sha256_original: string
  fields: FieldRow[]
}

export interface EnvelopeDetail extends Envelope {
  documents: DocumentRow[]
  signers: Signer[]
  can_manage?: boolean
}

export interface CompletionProof {
  envelope_id: number
  completed_at: string
  signature_level: 'SES'
  document: {
    id: number
    sha256_original: string
    sha256_signed: string
  }
  signers: Array<{
    id: number
    display_name: string
    status: string
    signed_at: string | null
    appearance: string | null
    cert_fingerprint: string | null
  }>
  validation: {
    valid: boolean
    signature_count: number
    signatures: Array<{
      field: string
      intact: boolean
      valid: boolean
      trusted: boolean
      bottom_line: boolean
    }>
  }
  timeline: Array<{
    action: string
    at: string
  }>
}

export interface ExternalLink {
  signer_id: number
  display_name: string
  path: string
  expires_at: string
}

export interface InboxItem {
  signer_id: number
  envelope_id: number
  title: string
  owner: string
  document_id: number
  field_count: number
}

export interface RetentionPolicy {
  owner: string
  draft_days: number
  terminal_days: number
  ledger_days: number
  auto_purge: boolean
  delete_files: boolean
  updated_at: string
  last_run_at: string | null
}

export interface RetentionCandidate {
  id: number
  title: string
  status: string
  updated_at: string
  document_count: number
  file_count: number
}

export interface RetentionEvent {
  id: number
  envelope_id: number
  envelope_status: string
  trigger: 'manual' | 'automatic'
  result: 'deleted' | 'failed' | 'skipped'
  file_disposition: 'trash_requested' | 'kept'
  file_count: number
  error_code: string | null
  /** Minimal locations for files deliberately retained in Nextcloud. */
  kept_paths: string[]
  at: string
}

export interface RetentionOverview {
  policy: RetentionPolicy
  candidates: RetentionCandidate[]
  candidate_count: number
  candidate_file_count: number
  events: RetentionEvent[]
  nextcloud_notice: string
}

export interface RetentionPurgeResult {
  deleted_ids: number[]
  failed_ids: number[]
  candidate_count: number
  overview: RetentionOverview
}

export interface PrivacyDetectedSpan {
  page: number
  type: string
  start: number
  end: number
}

export interface PrivacyReviewSpan extends PrivacyDetectedSpan {
  reasons: string[]
  review_confidence: string
}

export interface PrivacyReviewResult {
  schema_version: number
  scope: string
  pages: number
  characters: number
  detected_counts: Record<string, number>
  detected: PrivacyDetectedSpan[]
  review_counts: Record<string, number>
  review_candidates: PrivacyReviewSpan[]
  extraction: {
    method: string
    pages: number
    pages_with_text: number
    pages_without_text: number
    complete_for_image_only_pages: boolean
  }
}

function baseHeaders(): Record<string, string> {
  const h: Record<string, string> = {}
  const token = document.head.dataset.requesttoken
  if (token) h.requesttoken = token
  return h
}

async function ensureOk(res: Response): Promise<Response> {
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const body = await res.json()
      if (body?.detail) detail += `: ${body.detail}`
    } catch {
      /* body was not JSON */
    }
    throw new Error(detail)
  }
  return res
}

export async function apiGet<T>(path: string): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, { headers: baseHeaders() })
  return (await ensureOk(res)).json()
}

export async function apiJson<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers: { ...baseHeaders(), 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  return (await ensureOk(res)).json()
}

export async function apiDelete(path: string): Promise<void> {
  const res = await fetch(`${API_BASE}${path}`, { method: 'DELETE', headers: baseHeaders() })
  await ensureOk(res)
}

export async function apiUpload<T>(path: string, file: File): Promise<T> {
  const fd = new FormData()
  fd.append('file', file, file.name)
  const res = await fetch(`${API_BASE}${path}`, { method: 'POST', headers: baseHeaders(), body: fd })
  return (await ensureOk(res)).json()
}

export function contentUrl(documentId: number): string {
  return `${API_BASE}/documents/${documentId}/content`
}

export function originalContentUrl(documentId: number): string {
  return `${contentUrl(documentId)}?original=true`
}

export function envelopeExportUrl(envelopeId: number): string {
  return `${API_BASE}/envelopes/${envelopeId}/export`
}

/**
 * The signer's own IANA timezone, as the browser knows it.
 *
 * Sent with a signing request so a `date` field prints the day the signer is
 * actually living: the server runs on UTC, and someone signing late in the
 * evening would otherwise get the previous day's date onto a contract. It is
 * used to render the date and then dropped - a timezone is a weak location
 * signal and is stored nowhere.
 *
 * Returns null when the browser will not say, in which case the server falls
 * back to its configured zone.
 */
export function browserTimeZone(): string | null {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null
  } catch {
    return null
  }
}
