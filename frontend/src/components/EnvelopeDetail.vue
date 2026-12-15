<script setup lang="ts">
// Envelope detail: PDF upload, signer management, field editor.
//
// Coordinate contract (docs/ARCHITECTURE.md): the DB stores PDF points with
// origin BOTTOM-LEFT and a 0-based page index. pdf-elements works in PDF
// points with origin TOP-LEFT (1 CSS px = 1 pt at scale 1, verified in
// spike A), so we convert through the document's page_sizes on save/load.
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import PDFElements from '@libresign/pdf-elements'
import type {
  PDFElementObject,
  PDFElementsAddingEndedPayload,
  PDFElementsPublicApi,
} from '@libresign/pdf-elements'
import '@libresign/pdf-elements/dist/index.css'
import {
  apiDelete,
  apiGet,
  apiJson,
  apiUpload,
  contentUrl,
  envelopeExportUrl,
  originalContentUrl,
  type CompletionProof,
  type EnvelopeDetail,
  type ExternalLink,
  type FieldRow,
  type InboxItem,
  type PrivacyReviewResult,
  type Signer,
} from '../api'
import { dbYToEditorY, editorYToDbY, pageHeightOf, round2 } from '../coords'
import { envelopeStatusLabel, signerStatusLabel } from '../status'
import '../signingWorkflow.css'

const props = defineProps<{ envelopeId: number }>()
const emit = defineEmits<{ back: []; sign: [item: InboxItem] }>()

const envelope = ref<EnvelopeDetail | null>(null)
const error = ref('')
const busy = ref(false)
const dirty = ref(false)
const saveNotice = ref('')
const reviewBusy = ref(false)
const privacyReview = ref<PrivacyReviewResult | null>(null)
const completionProof = ref<CompletionProof | null>(null)

const pdfRef = ref<PDFElementsPublicApi | null>(null)
const viewerShell = ref<HTMLElement | null>(null)
const scale = ref(1)
const viewerKey = ref(0)
type RestorableObject = PDFElementObject & { pageIndex: number }
type PDFElementsZoomApi = PDFElementsPublicApi & {
  scale?: number
  commitZoom?: (nextScale: number) => void
}
const pendingRestore = ref<RestorableObject[]>([])
let fieldSnapshot: RestorableObject[] = []
const isPanning = ref(false)
const selectedField = ref<{
  docIndex: number
  pageIndex: number
  objectId: string
} | null>(null)

type PanSession = {
  pointerId: number
  startX: number
  startY: number
  scrollLeft: number
  scrollTop: number
  moved: boolean
}

let panSession: PanSession | null = null
let suppressNextViewerClick = false

const activeSignerId = ref<number | null>(null)
const placementKind = ref<string | null>(null)
const signerName = ref('')
const signerType = ref<'nc_user' | 'external'>('nc_user')
const signerRef = ref('')

const doc = computed(() => envelope.value?.documents?.[0] ?? null)
const isDraft = computed(() => envelope.value?.status === 'draft')
const documentDownloadName = computed(() => {
  const rawTitle = envelope.value?.title.trim() || 'filestead-sign-dokument'
  const safeTitle = rawTitle.replace(/[<>:"/\\|?*\u0000-\u001f]/g, '-')
  return `${safeTitle}.pdf`
})
const originalDownloadName = computed(() => documentDownloadName.value.replace(/\.pdf$/i, '-original.pdf'))
const canAddSigner = computed(
  () =>
    Boolean(signerName.value.trim()) &&
    Boolean(signerRef.value.trim()),
)

const SIGNER_COLORS = ['#f6c26b', '#7bc8a4', '#7da7f5', '#f39fb8', '#c7a4f5', '#a4d7c0']
const PRIVACY_TYPE_LABELS: Record<string, string> = {
  BIRTHDATE: 'Geburtsdatum',
  CREDIT_CARD: 'Kreditkartennummer',
  EMAIL: 'E-Mail-Adresse',
  IBAN: 'IBAN',
  KVNR: 'Krankenversichertennummer',
  PHONE: 'Telefonnummer',
  RVNR: 'Rentenversicherungsnummer',
  SALARY: 'Gehaltsbetrag',
  TAX_ID: 'Steuer-ID',
}

function signerColor(signerId: unknown): string {
  if (signerId == null || !envelope.value) return '#d0d0d0'
  const idx = envelope.value.signers.findIndex((s) => s.id === signerId)
  return idx >= 0 ? SIGNER_COLORS[idx % SIGNER_COLORS.length] : '#d0d0d0'
}

function signerLabel(signerId: unknown): string {
  const s = envelope.value?.signers.find((x) => x.id === signerId)
  return s ? s.display_name : 'ohne Person'
}

function privacyTypeLabel(type: string): string {
  return PRIVACY_TYPE_LABELS[type] ?? type
}

function reviewReasonLabel(reason: string): string {
  if (reason === 'ocr_confusable_character') return 'mögliche OCR-Zeichenverwechslung'
  if (reason === 'irregular_spacing') return 'auffällige Abstände'
  return reason
}

const KIND_LABELS: Record<string, string> = {
  signature: 'Unterschrift',
  initials: 'Initialen',
  date: 'Datum',
  text: 'Text',
  checkbox: 'Haken',
}

function pageHeight(page: number): number {
  return pageHeightOf(doc.value?.page_sizes ?? null, page)
}

function pageWidth(page: number): number {
  const width = doc.value?.page_sizes?.[page]?.[0]
  return typeof width === 'number' && width > 0 ? width : 612
}

function dbFieldToObject(f: FieldRow): PDFElementObject & { pageIndex: number } {
  return {
    x: f.x,
    y: dbYToEditorY(pageHeight(f.page), f.y, f.h),
    width: f.w,
    height: f.h,
    label: KIND_LABELS[f.kind] ?? f.kind,
    resizable: true,
    fieldKind: f.kind,
    signerId: f.signer_id,
    pageIndex: f.page,
  }
}

function objectToDbField(o: PDFElementObject): FieldRow {
  const page = ((o as Record<string, unknown>).pageIndex as number) ?? 0
  return {
    page,
    x: round2(o.x),
    y: editorYToDbY(pageHeight(page), o.y, o.height),
    w: round2(o.width),
    h: round2(o.height),
    kind: ((o as Record<string, unknown>).fieldKind as string) ?? 'signature',
    signer_id: (((o as Record<string, unknown>).signerId as number) ?? null),
    required: true,
  }
}

async function load() {
  error.value = ''
  try {
    envelope.value = await apiGet<EnvelopeDetail>(`/envelopes/${props.envelopeId}`)
    completionProof.value =
      envelope.value.status === 'done'
        ? await apiGet<CompletionProof>(`/envelopes/${props.envelopeId}/completion`)
        : null
    // The completed PDF already contains the visible signature appearances.
    // Planning overlays would cover those final marks and falsely look unsigned.
    fieldSnapshot =
      envelope.value.status === 'done' ? [] : (doc.value?.fields ?? []).map(dbFieldToObject)
    pendingRestore.value = fieldSnapshot.map((object) => ({ ...object }))
    if (activeSignerId.value === null && envelope.value.signers.length) {
      activeSignerId.value = envelope.value.signers[0].id
    }
    dirty.value = false
    viewerKey.value += 1
  } catch (e) {
    error.value = `Laden fehlgeschlagen (${e}).`
  }
}

function formatEvidenceTime(value: string | null): string {
  if (!value) return 'Noch nicht vorhanden'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('de-DE', {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(date)
}

function appearanceLabel(value: string | null): string {
  if (value === 'typed') return 'Name eingetippt'
  if (value === 'drawn') return 'Handschriftlich gezeichnet'
  if (value === 'image') return 'Signaturbild'
  return 'Elektronisch signiert'
}

function signerProof(signerId: number) {
  return completionProof.value?.signers.find((signer) => signer.id === signerId) ?? null
}

const TIMELINE_LABELS: Record<string, string> = {
  'envelope.created': 'Vorgang angelegt',
  'envelope.sent': 'Zur Unterschrift versendet',
  'signer.signed': 'Unterschrift angebracht',
  'envelope.completed': 'Vorgang abgeschlossen',
}

function timelineLabel(action: string): string {
  return TIMELINE_LABELS[action] ?? action
}

async function refreshSigners() {
  const detail = await apiGet<EnvelopeDetail>(`/envelopes/${props.envelopeId}`)
  if (envelope.value) envelope.value.signers = detail.signers
}

let restoreAttempts = 0
// Held so leaving the view cancels the retry chain instead of letting it run
// on for up to 5s against a destroyed component instance.
let restoreTimer: ReturnType<typeof setTimeout> | undefined

function onEndInit() {
  restoreAttempts = 0
  tryRestore()
}

function tryRestore() {
  // addObjectToPage returns false while the target page is not rendered
  // yet (end-init fires before the per-page object arrays exist), so keep
  // retrying briefly until every stored field found its page.
  const pending = pendingRestore.value
  if (!pending.length) return
  const failed: typeof pending = []
  for (const o of pending) {
    if (!pdfRef.value?.addObjectToPage(o, o.pageIndex, 0)) failed.push(o)
  }
  pendingRestore.value = failed
  if (failed.length && restoreAttempts++ < 20) restoreTimer = setTimeout(tryRestore, 250)
}

function snapshot() {
  const objs = pdfRef.value?.getAllObjects() ?? []
  const rendered: RestorableObject[] = objs.map((o) => ({
    ...o,
    pageIndex: ((o as Record<string, unknown>).pageIndex as number) ?? 0,
  }))
  // A rapid sequence of zoom steps can rebuild the viewer again before the
  // previous rebuild restored every field. Keep a durable snapshot separate
  // from the short-lived retry queue so an empty intermediate viewer cannot
  // erase fields during Ctrl+wheel zoom.
  if (pendingRestore.value.length) {
    const unique = new Map<string, RestorableObject>()
    for (const object of [...pendingRestore.value, ...rendered]) {
      const record = object as Record<string, unknown>
      const key = object.id
        ? `id:${object.id}`
        : [
            object.pageIndex,
            object.x,
            object.y,
            object.width,
            object.height,
            record.fieldKind,
            record.signerId,
          ].join(':')
      unique.set(key, object)
    }
    fieldSnapshot = [...unique.values()]
  } else if (rendered.length || fieldSnapshot.length === 0) {
    fieldSnapshot = rendered
  }
  pendingRestore.value = fieldSnapshot.map((object) => ({ ...object }))
}

function setZoom(next: number) {
  const zoomApi = pdfRef.value as PDFElementsZoomApi | null
  if (typeof zoomApi?.commitZoom === 'function') {
    zoomApi.commitZoom(next)
  } else if (zoomApi) {
    zoomApi.scale = next
  }
  scale.value = next
}

function isTextEntryTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  return (
    target.isContentEditable ||
    target.matches('input, textarea, select, [role="textbox"]') ||
    Boolean(target.closest('[contenteditable="true"]'))
  )
}

function selectField(payload: {
  docIndex: number
  pageIndex: number
  object: PDFElementObject
}) {
  if (!payload.object.id) return
  selectedField.value = {
    docIndex: payload.docIndex,
    pageIndex: payload.pageIndex,
    objectId: payload.object.id,
  }
}

function onObjectDeleted(payload: {
  object: PDFElementObject
  docIndex: number
  pageIndex: number
}) {
  if (selectedField.value?.objectId === payload.object.id) {
    selectedField.value = null
  }
  fieldSnapshot = fieldSnapshot.filter((object) => object.id !== payload.object.id)
  dirty.value = true
  saveNotice.value = ''
}

function selectedObject(): PDFElementObject | null {
  const selected = selectedField.value
  if (!selected) return null
  return (
    pdfRef.value
      ?.getAllObjects(selected.docIndex)
      .find((object) => object.id === selected.objectId) ?? null
  )
}

function deleteSelectedField() {
  const selected = selectedField.value
  if (!selected) return
  pdfRef.value?.deleteObject(selected.docIndex, selected.objectId)
}

function duplicateSelectedField() {
  const selected = selectedField.value
  if (!selected) return
  const previousIds = new Set(
    (pdfRef.value?.getAllObjects(selected.docIndex) ?? []).map((object) => object.id),
  )
  pdfRef.value?.duplicateObject(selected.docIndex, selected.objectId)
  const duplicate = (pdfRef.value?.getAllObjects(selected.docIndex) ?? []).find(
    (object) => object.id && !previousIds.has(object.id),
  )
  if (duplicate?.id) {
    selectedField.value = {
      docIndex: selected.docIndex,
      pageIndex:
        ((duplicate as Record<string, unknown>).pageIndex as number) ?? selected.pageIndex,
      objectId: duplicate.id,
    }
  }
  snapshot()
  dirty.value = true
  saveNotice.value = ''
}

function nudgeSelectedField(key: string, largeStep: boolean) {
  const selected = selectedField.value
  const object = selectedObject()
  if (!selected || !object?.id) return

  const step = largeStep ? 10 : 1
  const delta = {
    ArrowLeft: { x: -step, y: 0 },
    ArrowRight: { x: step, y: 0 },
    ArrowUp: { x: 0, y: -step },
    ArrowDown: { x: 0, y: step },
  }[key]
  if (!delta) return

  const page =
    ((object as Record<string, unknown>).pageIndex as number) ?? selected.pageIndex
  const x = Math.min(
    Math.max(object.x + delta.x, 0),
    Math.max(pageWidth(page) - object.width, 0),
  )
  const y = Math.min(
    Math.max(object.y + delta.y, 0),
    Math.max(pageHeight(page) - object.height, 0),
  )
  pdfRef.value?.updateObject(selected.docIndex, object.id, { x, y })
  snapshot()
  dirty.value = true
  saveNotice.value = ''
}

function stepZoom(direction: 1 | -1) {
  const zoomSteps = [0.5, 1, 1.5]
  const currentIndex = zoomSteps.indexOf(scale.value)
  const startIndex = currentIndex >= 0 ? currentIndex : 1
  const nextIndex = Math.min(Math.max(startIndex + direction, 0), zoomSteps.length - 1)
  if (zoomSteps[nextIndex] !== scale.value) setZoom(zoomSteps[nextIndex])
}

function handleViewerWheel(event: WheelEvent) {
  if (
    !(event.target instanceof Node) ||
    !viewerShell.value?.contains(event.target) ||
    !(event.ctrlKey || event.metaKey) ||
    event.deltaY === 0
  ) {
    return
  }
  event.preventDefault()
  event.stopPropagation()
  event.stopImmediatePropagation()
  const factor = 1 - event.deltaY * 0.002
  const nextScale = Math.max(0.5, Math.min(3, scale.value * factor))
  setZoom(Math.round(nextScale * 100) / 100)
}

function consumeEditorShortcut(event: KeyboardEvent) {
  event.preventDefault()
  event.stopImmediatePropagation()
}

function handleEditorShortcut(event: KeyboardEvent) {
  if (!isDraft.value || !doc.value) return

  const commandKey = event.ctrlKey || event.metaKey
  const key = event.key.toLowerCase()
  if (commandKey && key === 's') {
    consumeEditorShortcut(event)
    if (!busy.value) void save()
    return
  }

  if (isTextEntryTarget(event.target)) return

  if (event.key === 'Escape' && placementKind.value) {
    consumeEditorShortcut(event)
    cancelPlacement()
    return
  }
  if ((event.key === 'Delete' || event.key === 'Backspace') && selectedField.value) {
    consumeEditorShortcut(event)
    deleteSelectedField()
    return
  }
  if (commandKey && key === 'd' && selectedField.value) {
    consumeEditorShortcut(event)
    duplicateSelectedField()
    return
  }
  if (
    selectedField.value &&
    !commandKey &&
    !event.altKey &&
    ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)
  ) {
    consumeEditorShortcut(event)
    nudgeSelectedField(event.key, event.shiftKey)
    return
  }
  if (commandKey && key === '0') {
    consumeEditorShortcut(event)
    setZoom(1)
    return
  }
  if (commandKey && (event.key === '+' || event.key === '=')) {
    consumeEditorShortcut(event)
    stepZoom(1)
    return
  }
  if (commandKey && event.key === '-') {
    consumeEditorShortcut(event)
    stepZoom(-1)
  }
}

function pdfScrollContainer(): HTMLElement | null {
  return viewerShell.value?.querySelector<HTMLElement>('.pdf-elements-root') ?? null
}

function isPanControl(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    Boolean(
      target.closest(
        '.draggable-wrapper, .draggable-element, .resize-handle, .pdf-elements-actions-toolbar, button, input, select, textarea, a, [contenteditable="true"]',
      ),
    )
  )
}

function startDocumentPan(event: PointerEvent) {
  const targetIsControl = isPanControl(event.target)
  if (!targetIsControl && !placementKind.value) {
    selectedField.value = null
  }
  if (
    event.button !== 0 ||
    event.pointerType === 'touch' ||
    placementKind.value ||
    targetIsControl
  ) {
    return
  }

  const container = pdfScrollContainer()
  if (
    !container ||
    (container.scrollWidth <= container.clientWidth &&
      container.scrollHeight <= container.clientHeight)
  ) {
    return
  }

  panSession = {
    pointerId: event.pointerId,
    startX: event.clientX,
    startY: event.clientY,
    scrollLeft: container.scrollLeft,
    scrollTop: container.scrollTop,
    moved: false,
  }
  viewerShell.value?.setPointerCapture(event.pointerId)
}

function moveDocumentPan(event: PointerEvent) {
  if (!panSession || panSession.pointerId !== event.pointerId) return

  const deltaX = event.clientX - panSession.startX
  const deltaY = event.clientY - panSession.startY
  if (!panSession.moved && Math.hypot(deltaX, deltaY) < 4) return

  panSession.moved = true
  isPanning.value = true
  const container = pdfScrollContainer()
  if (container) {
    container.scrollLeft = panSession.scrollLeft - deltaX
    container.scrollTop = panSession.scrollTop - deltaY
  }
  event.preventDefault()
}

function endDocumentPan(event: PointerEvent) {
  if (!panSession || panSession.pointerId !== event.pointerId) return

  const moved = panSession.moved
  panSession = null
  isPanning.value = false
  if (viewerShell.value?.hasPointerCapture(event.pointerId)) {
    viewerShell.value.releasePointerCapture(event.pointerId)
  }
  if (moved) {
    suppressNextViewerClick = true
    window.setTimeout(() => {
      suppressNextViewerClick = false
    })
  }
}

function suppressPanClick(event: MouseEvent) {
  if (!suppressNextViewerClick) return
  suppressNextViewerClick = false
  event.preventDefault()
  event.stopPropagation()
}

function addField(kind: string) {
  if (activeSignerId.value === null) {
    error.value = 'Bitte zuerst einen Unterzeichner anlegen und auswählen.'
    return
  }
  error.value = ''
  placementKind.value = kind
  const sizes: Record<string, { width: number; height: number }> = {
    signature: { width: 180, height: 60 },
    initials: { width: 70, height: 35 },
    checkbox: { width: 24, height: 24 },
  }
  const size = sizes[kind] ?? { width: 140, height: 28 }
  pdfRef.value?.startAddingElement({
    x: 0,
    y: 0,
    ...size,
    label: KIND_LABELS[kind] ?? kind,
    resizable: true,
    fieldKind: kind,
    signerId: activeSignerId.value,
  })
}

function onAddingEnded(payload: PDFElementsAddingEndedPayload) {
  if (payload.reason === 'placed') {
    const placed: RestorableObject = {
      ...payload.object,
      pageIndex: payload.pageIndex,
    }
    fieldSnapshot = [
      ...fieldSnapshot.filter((object) => object.id !== placed.id),
      placed,
    ]
    dirty.value = true
    saveNotice.value = ''
    if (payload.object.id) {
      selectedField.value = {
        docIndex: payload.docIndex,
        pageIndex: payload.pageIndex,
        objectId: payload.object.id,
      }
    }
  }
  placementKind.value = null
}

function cancelPlacement() {
  pdfRef.value?.cancelAdding()
  placementKind.value = null
}

async function save() {
  if (!doc.value) return
  busy.value = true
  error.value = ''
  saveNotice.value = ''
  try {
    snapshot()
    const fields = fieldSnapshot.map(objectToDbField)
    const savedFields = await apiJson<FieldRow[]>(
      'PUT',
      `/documents/${doc.value.id}/fields`,
      fields,
    )
    doc.value.fields = savedFields
    dirty.value = false
    saveNotice.value =
      savedFields.length === 0
        ? 'Gespeichert. Es sind keine Signaturfelder gesetzt.'
        : `${savedFields.length} ${savedFields.length === 1 ? 'Signaturfeld' : 'Signaturfelder'} gespeichert.`
  } catch (e) {
    error.value = `Speichern fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
  }
}

async function onUpload(ev: Event) {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  busy.value = true
  error.value = ''
  try {
    await apiUpload(`/envelopes/${props.envelopeId}/documents`, file)
    privacyReview.value = null
    await load()
  } catch (e) {
    error.value = `Upload fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
    input.value = ''
  }
}

async function runPrivacyReview() {
  if (!doc.value) return
  reviewBusy.value = true
  error.value = ''
  try {
    privacyReview.value = await apiJson<PrivacyReviewResult>(
      'POST',
      `/documents/${doc.value.id}/privacy-review`,
    )
  } catch (e) {
    error.value = `Datenschutz-Check fehlgeschlagen (${e}).`
  } finally {
    reviewBusy.value = false
  }
}

async function addSigner() {
  if (!canAddSigner.value) return
  busy.value = true
  error.value = ''
  try {
    const created = await apiJson<Signer>('POST', `/envelopes/${props.envelopeId}/signers`, {
      type: signerType.value,
      display_name: signerName.value.trim(),
      order_index: envelope.value?.signers.length ?? 0,
      nc_uid: signerType.value === 'nc_user' ? signerRef.value.trim() : null,
      email: signerType.value === 'external' ? signerRef.value.trim() || null : null,
    })
    signerName.value = ''
    signerRef.value = ''
    if (envelope.value) {
      envelope.value.signers = [...envelope.value.signers, created]
      activeSignerId.value = created.id
    } else {
      await refreshSigners()
    }
  } catch (e) {
    error.value = `Unterzeichner anlegen fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
  }
}

async function addCurrentUserSigner() {
  if (!envelope.value || envelope.value.signers.some((s) => s.nc_uid === envelope.value?.created_by)) {
    return
  }
  busy.value = true
  error.value = ''
  try {
    const created = await apiJson<Signer>('POST', `/envelopes/${props.envelopeId}/signers`, {
      type: 'nc_user',
      display_name: envelope.value.created_by,
      order_index: envelope.value.signers.length,
      nc_uid: envelope.value.created_by,
      email: null,
    })
    envelope.value.signers = [...envelope.value.signers, created]
    activeSignerId.value = created.id
  } catch (e) {
    error.value = `Eigenes Konto hinzufügen fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
  }
}

const externalLinks = ref<ExternalLink[]>([])

const actionableExternalSignerId = computed<number | null>(() => {
  const signer = envelope.value?.signers.find((candidate) => candidate.status === 'notified')
  return signer?.type === 'external' ? signer.id : null
})

const actionableExternalLinks = computed(() =>
  externalLinks.value.filter((link) => link.signer_id === actionableExternalSignerId.value),
)

const ownSigningTask = computed<InboxItem | null>(() => {
  const current = envelope.value
  const currentDocument = doc.value
  if (!current || !currentDocument || current.status !== 'out') return null
  const signer = current.signers.find(
    (candidate) =>
      candidate.type === 'nc_user' &&
      candidate.nc_uid === current.created_by &&
      candidate.status === 'notified',
  )
  if (!signer) return null
  return {
    signer_id: signer.id,
    envelope_id: current.id,
    title: current.title,
    owner: current.created_by,
    document_id: currentDocument.id,
    field_count: currentDocument.fields.filter((field) => field.signer_id === signer.id).length,
  }
})

function openOwnSigningTask() {
  if (ownSigningTask.value) emit('sign', ownSigningTask.value)
}

async function send() {
  if (!doc.value || !envelope.value) return
  busy.value = true
  error.value = ''
  try {
    snapshot()
    const fields = fieldSnapshot.map(objectToDbField)
    await apiJson('PUT', `/documents/${doc.value.id}/fields`, fields)
    const detail = await apiJson<EnvelopeDetail & { external_links?: ExternalLink[] }>(
      'POST',
      `/envelopes/${props.envelopeId}/send`,
    )
    externalLinks.value = detail.external_links ?? []
    await load()
  } catch (e) {
    error.value = `Senden fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
  }
}

function linkUrl(link: ExternalLink): string {
  return `${window.location.origin}${link.path}`
}

async function copyLink(link: ExternalLink) {
  try {
    await navigator.clipboard.writeText(linkUrl(link))
  } catch {
    /* clipboard may be unavailable; the URL stays visible for manual copy */
  }
}

async function regenerateLink(signerId: number) {
  busy.value = true
  try {
    const link = await apiJson<ExternalLink>('POST', `/signers/${signerId}/link`)
    const others = externalLinks.value.filter((l) => l.signer_id !== signerId)
    externalLinks.value = [...others, link]
    await load()
  } catch (e) {
    error.value = `Neuer Link fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
  }
}

async function voidEnvelope() {
  busy.value = true
  error.value = ''
  try {
    await apiJson('POST', `/envelopes/${props.envelopeId}/void`)
    externalLinks.value = []
    await load()
  } catch (e) {
    error.value = `Zurückziehen fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
  }
}

async function toggleRetentionHold() {
  if (!envelope.value?.can_manage) return
  busy.value = true
  error.value = ''
  try {
    const enabled = !Boolean(envelope.value.retention_hold)
    await apiJson('PUT', `/envelopes/${props.envelopeId}/retention-hold`, { enabled })
    envelope.value.retention_hold = enabled
    saveNotice.value = enabled
      ? 'Aufbewahrungssperre gesetzt. Automatische Löschung ist ausgeschlossen.'
      : 'Aufbewahrungssperre aufgehoben.'
  } catch (e) {
    error.value = `Aufbewahrungssperre konnte nicht geändert werden (${e}).`
  } finally {
    busy.value = false
  }
}

async function revokeReceipt(signerId: number) {
  if (!window.confirm('Diesen Beleglink sofort sperren?')) return
  busy.value = true
  error.value = ''
  try {
    await apiDelete(`/signers/${signerId}/receipt`)
    saveNotice.value = 'Beleglink wurde gesperrt.'
  } catch (e) {
    error.value = `Beleglink konnte nicht gesperrt werden (${e}).`
  } finally {
    busy.value = false
  }
}

async function removeSigner(signerId: number) {
  busy.value = true
  error.value = ''
  try {
    await apiDelete(`/signers/${signerId}`)
    const objs = pdfRef.value?.getAllObjects() ?? []
    for (const o of objs) {
      if ((o as Record<string, unknown>).signerId === signerId && o.id) {
        pdfRef.value?.updateObject(0, o.id, { signerId: null } as Partial<PDFElementObject>)
      }
    }
    if (activeSignerId.value === signerId) activeSignerId.value = null
    await refreshSigners()
    dirty.value = true
  } catch (e) {
    error.value = `Entfernen fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  window.addEventListener('keydown', handleEditorShortcut, true)
  window.addEventListener('wheel', handleViewerWheel, { capture: true, passive: false })
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleEditorShortcut, true)
  window.removeEventListener('wheel', handleViewerWheel, true)
  clearTimeout(restoreTimer)
})

load()
</script>

<template>
  <div class="filestead-sign-detail">
    <div class="filestead-sign-toolbar">
      <button type="button" @click="emit('back')">&larr; Zurück</button>
      <h3 v-if="envelope">
        {{ envelope.title }}
        <span class="cs-stamp" :data-status="envelope.status">{{ envelopeStatusLabel(envelope.status) }}</span>
      </h3>
      <template v-if="doc && isDraft">
        <span class="filestead-sign-sep"></span>
        <!-- Field palette: each button wears the silhouette of the field it
             places, so the row is read by shape rather than by label. -->
        <span class="cs-palette">
          <button id="btn-field-signature" type="button" class="cs-fieldbtn" :class="{ active: placementKind === 'signature' }" data-kind="signature" :disabled="busy || activeSignerId === null" :aria-pressed="placementKind === 'signature'" @click="addField('signature')">Unterschrift</button>
          <button id="btn-field-initials" type="button" class="cs-fieldbtn" :class="{ active: placementKind === 'initials' }" data-kind="initials" :disabled="busy || activeSignerId === null" :aria-pressed="placementKind === 'initials'" @click="addField('initials')">Initialen</button>
          <button id="btn-field-date" type="button" class="cs-fieldbtn" :class="{ active: placementKind === 'date' }" data-kind="date" :disabled="busy || activeSignerId === null" :aria-pressed="placementKind === 'date'" @click="addField('date')">Datum</button>
          <button id="btn-field-text" type="button" class="cs-fieldbtn" :class="{ active: placementKind === 'text' }" data-kind="text" :disabled="busy || activeSignerId === null" :aria-pressed="placementKind === 'text'" @click="addField('text')">Text</button>
          <button id="btn-field-checkbox" type="button" class="cs-fieldbtn" :class="{ active: placementKind === 'checkbox' }" data-kind="checkbox" :disabled="busy || activeSignerId === null" :aria-pressed="placementKind === 'checkbox'" @click="addField('checkbox')">Haken</button>
        </span>
        <label class="filestead-sign-assignee-label" for="filestead-sign-active-signer">Feld für</label>
        <select id="filestead-sign-active-signer" v-model="activeSignerId" title="Neue Felder gehören zu" @change="cancelPlacement">
          <option :value="null" disabled>Unterzeichner wählen</option>
          <option v-for="s in envelope?.signers" :key="s.id" :value="s.id">{{ s.display_name }}</option>
        </select>
        <span class="filestead-sign-sep"></span>
        <span class="cs-zoom">
          <button type="button" @click="setZoom(0.5)">50%</button>
          <button type="button" @click="setZoom(1)">100%</button>
          <button type="button" @click="setZoom(1.5)">150%</button>
        </span>
        <span class="cs-toolbar-spacer"></span>
        <button id="btn-save-fields" type="button" :disabled="busy" @click="save">
          {{ saveNotice ? 'Gespeichert ✓' : `Speichern${dirty ? ' *' : ''}` }}
        </button>
        <button
          id="btn-send"
          type="button"
          class="filestead-sign-primary"
          :disabled="busy || !envelope?.signers.length"
          title="Speichert und startet den Signaturlauf"
          @click="send"
        >
          Senden
        </button>
      </template>
      <template v-if="doc && envelope">
        <span class="filestead-sign-sep"></span>
        <a
          id="filestead-sign-download-pdf"
          class="filestead-sign-toolbar-link"
          :href="contentUrl(doc.id)"
          :download="documentDownloadName"
        >
          {{ envelope.status === 'done' ? 'Signiertes PDF' : 'PDF herunterladen' }}
        </a>
        <a
          v-if="envelope.status === 'done'"
          id="filestead-sign-download-original"
          class="filestead-sign-toolbar-link"
          :href="originalContentUrl(doc.id)"
          :download="originalDownloadName"
        >
          Original
        </a>
        <a
          id="filestead-sign-export-data"
          class="filestead-sign-toolbar-link"
          :href="envelopeExportUrl(envelope.id)"
          :download="`filestead-sign-envelope-${envelope.id}-export.json`"
        >
          Datenexport
        </a>
      </template>
    </div>

    <p v-if="doc && isDraft" class="filestead-sign-placement-guide" :class="{ active: placementKind }" aria-live="polite">
      <template v-if="!envelope?.signers.length">
        <strong>Schritt 1:</strong> Links zuerst einen Unterzeichner anlegen oder dich selbst hinzufügen.
      </template>
      <template v-else-if="placementKind">
        <strong>{{ KIND_LABELS[placementKind] }}</strong> für
        <strong>{{ signerLabel(activeSignerId) }}</strong> ist ausgewählt.
        Jetzt die gewünschte Stelle direkt im Dokument anklicken. Mit Esc abbrechen.
      </template>
      <template v-else>
        <strong>Schritt 2:</strong> Oben den Unterzeichner und „Unterschrift“ wählen,
        danach die gewünschte Stelle im Dokument anklicken und speichern.
        Das Dokument kannst du in jeder Zoomstufe auf einer freien Fläche greifen und
        ziehen. Mit Strg + Mausrad zoomst du hinein oder heraus.
      </template>
    </p>

    <p v-if="error" class="filestead-sign-error">{{ error }}</p>
    <p v-if="saveNotice" class="filestead-sign-save-notice" role="status" aria-live="polite">
      {{ saveNotice }}
    </p>

    <section
      v-if="envelope?.status === 'done' && completionProof"
      id="filestead-sign-completion"
      class="filestead-sign-completion"
      aria-labelledby="filestead-sign-completion-title"
    >
      <div class="filestead-sign-completion-lead">
        <span class="filestead-sign-completion-seal" aria-hidden="true">✓</span>
        <div>
          <p class="filestead-sign-completion-kicker">Abschlussnachweis</p>
          <h3 id="filestead-sign-completion-title">Vollständig unterschrieben</h3>
          <p>
            Abgeschlossen am {{ formatEvidenceTime(completionProof.completed_at) }}.
            Das unten angezeigte PDF ist die endgültige, sichtbar signierte Fassung.
          </p>
        </div>
      </div>
      <dl class="filestead-sign-proof-grid">
        <div>
          <dt>Kryptografische Prüfung</dt>
          <dd :data-valid="completionProof.validation.valid">
            {{ completionProof.validation.valid ? 'Bestanden' : 'Prüfung fehlgeschlagen' }}
          </dd>
        </div>
        <div>
          <dt>Eingebettete Signaturen</dt>
          <dd>{{ completionProof.validation.signature_count }}</dd>
        </div>
        <div>
          <dt>Signaturstufe</dt>
          <dd>Einfache elektronische Signatur (SES)</dd>
        </div>
        <div>
          <dt>Dateiintegrität</dt>
          <dd :data-valid="Boolean(completionProof.document.sha256_signed)">Hash bestätigt</dd>
        </div>
      </dl>
      <p class="filestead-sign-proof-note">
        Filestead Sign bestätigt die technische Unversehrtheit und die Signaturen gegen die
        interne App-Zertifizierungsstelle. Dies ist keine qualifizierte elektronische
        Signatur und keine behördliche Identitätsprüfung.
      </p>
    </section>

    <div v-if="envelope && envelope.status === 'out' && envelope.created_by" class="filestead-sign-outbar">
      <div v-if="ownSigningTask" class="filestead-sign-own-signing-call">
        <div>
          <strong>Du bist jetzt an der Reihe</strong>
          <small>Der Vorgang ist versendet. Öffne jetzt direkt deine Signaturaufgabe.</small>
        </div>
        <button
          id="filestead-sign-sign-own"
          type="button"
          class="filestead-sign-primary"
          :disabled="busy"
          @click="openOwnSigningTask"
        >
          Jetzt unterschreiben
        </button>
      </div>
      <template v-if="actionableExternalLinks.length">
        <div v-for="link in actionableExternalLinks" :key="link.signer_id" class="filestead-sign-extlink">
          <div>
            <strong>{{ link.display_name }}</strong>
            <small>Die Einladung ist bereit.</small>
          </div>
          <div class="filestead-sign-extlink-actions">
            <a
              class="filestead-sign-primary filestead-sign-open-invitation"
              :href="linkUrl(link)"
              target="_blank"
              rel="noopener noreferrer"
            >
              Einladung öffnen
            </a>
            <button type="button" @click="copyLink(link)">Link kopieren</button>
            <button type="button" @click="regenerateLink(link.signer_id)">Neue Einladung erzeugen</button>
          </div>
        </div>
      </template>
      <template v-else>
        <button
          v-for="s in envelope.signers.filter((x) => x.id === actionableExternalSignerId)"
          :key="s.id"
          type="button"
          @click="regenerateLink(s.id)"
        >
          Link für {{ s.display_name }} erzeugen
        </button>
      </template>
      <button type="button" class="filestead-sign-x" :disabled="busy" @click="voidEnvelope">
        Vorgang zurückziehen
      </button>
    </div>

    <section v-if="envelope?.can_manage" class="filestead-sign-retention-hold">
      <div>
        <strong>Aufbewahrungssperre</strong>
        <small v-if="envelope.retention_hold">
          Dieser Vorgang wird von Vorschau und automatischer Bereinigung ausgeschlossen.
        </small>
        <small v-else>
          Keine Sperre gesetzt. Die allgemeinen Aufbewahrungsregeln gelten.
        </small>
      </div>
      <button
        id="filestead-sign-retention-hold"
        type="button"
        :aria-pressed="Boolean(envelope.retention_hold)"
        :disabled="busy"
        @click="toggleRetentionHold"
      >
        {{ envelope.retention_hold ? 'Sperre aufheben' : 'Sperre setzen' }}
      </button>
    </section>

    <div v-if="envelope && !doc" class="filestead-sign-upload">
      <template v-if="isDraft">
        <p>Noch kein Dokument. PDF hochladen:</p>
        <input id="filestead-sign-upload-input" type="file" accept="application/pdf" :disabled="busy" @change="onUpload" />
      </template>
      <p v-else>Kein Dokument vorhanden.</p>
    </div>

    <div v-else-if="doc" class="filestead-sign-editor">
      <aside class="filestead-sign-side">
        <h4>Unterzeichner</h4>
        <ul class="filestead-sign-signerlist">
          <li v-for="s in envelope?.signers" :key="s.id">
            <span class="filestead-sign-dot" :style="{ background: signerColor(s.id) }"></span>
            {{ s.display_name }}
            <small v-if="s.type === 'nc_user' || s.email">
              {{ s.type === 'nc_user' ? s.nc_uid : s.email }}
            </small>
            <span v-if="!isDraft" class="cs-stamp cs-stamp-sm" :data-status="s.status">{{ signerStatusLabel(s.status) }}</span>
            <small v-if="signerProof(s.id)" class="filestead-sign-signer-evidence">
              {{ formatEvidenceTime(signerProof(s.id)?.signed_at ?? null) }}
              · {{ appearanceLabel(signerProof(s.id)?.appearance ?? null) }}
            </small>
            <small v-if="s.type === 'external' && s.delivery" class="filestead-sign-delivery-state">
              <template v-if="s.delivery.last_mail_status === 'sent'">
                E-Mail versendet
              </template>
              <template v-else-if="s.delivery.last_mail_status === 'failed'">
                E-Mail-Versand fehlgeschlagen
              </template>
              <template v-else-if="s.delivery.last_mail_status === 'disabled'">
                E-Mail-Versand nicht konfiguriert
              </template>
              <template v-if="s.delivery.email_verified_at"> · Adresse bestätigt</template>
            </small>
            <button
              v-if="envelope?.can_manage && envelope.status === 'out' && s.id === actionableExternalSignerId"
              type="button"
              class="filestead-sign-reminder"
              :disabled="busy"
              @click="regenerateLink(s.id)"
            >
              Einladung erneut senden
            </button>
            <button
              v-if="envelope?.can_manage && s.type === 'external' && s.status === 'signed'"
              type="button"
              class="filestead-sign-receipt-revoke"
              :disabled="busy"
              @click="revokeReceipt(s.id)"
            >
              Beleglink sperren
            </button>
            <button v-if="isDraft" type="button" class="filestead-sign-x" title="Entfernen" @click="removeSigner(s.id)">x</button>
          </li>
        </ul>
        <form v-if="isDraft" class="filestead-sign-signerform" @submit.prevent="addSigner">
          <button
            id="filestead-sign-add-self"
            type="button"
            class="cs-btn-ink"
            :disabled="busy || envelope?.signers.some((s) => s.nc_uid === envelope?.created_by)"
            @click="addCurrentUserSigner"
          >
            Mich selbst hinzufügen
          </button>
          <span class="filestead-sign-form-separator">oder andere Person</span>
          <input v-model="signerName" placeholder="Anzeigename" maxlength="200" />
          <select v-model="signerType" @change="signerRef = ''">
            <option value="nc_user">Nextcloud-Konto</option>
            <option value="external">Extern</option>
          </select>
          <label for="filestead-sign-signer-ref">
            {{ signerType === 'nc_user' ? 'Konto-ID' : 'E-Mail-Adresse' }}
          </label>
          <input
            id="filestead-sign-signer-ref"
            v-model="signerRef"
            :placeholder="signerType === 'nc_user' ? 'Konto-ID' : 'name@beispiel.de'"
            :type="signerType === 'external' ? 'email' : 'text'"
            required
          />
          <button type="submit" :disabled="busy || !canAddSigner">Hinzufügen</button>
        </form>
        <p class="filestead-sign-hint">
          Felder platzieren: oben Person und Feldtyp wählen, dann auf die Seite klicken.
          Verschieben und Größe ändern direkt am Feld.
        </p>
        <details v-if="isDraft" class="filestead-sign-shortcuts">
          <summary>Tastaturkürzel</summary>
          <dl>
            <div><dt><kbd>Strg</kbd> + <kbd>S</kbd></dt><dd>Speichern</dd></div>
            <div>
              <dt><kbd>Entf</kbd> / <kbd>Rücktaste</kbd></dt>
              <dd>Ausgewähltes Feld löschen</dd>
            </div>
            <div><dt><kbd>↑</kbd> <kbd>↓</kbd> <kbd>←</kbd> <kbd>→</kbd></dt><dd>Feld verschieben</dd></div>
            <div><dt><kbd>Umschalt</kbd> + Pfeil</dt><dd>Um 10 Punkte verschieben</dd></div>
            <div><dt><kbd>Strg</kbd> + <kbd>D</kbd></dt><dd>Feld duplizieren</dd></div>
            <div><dt><kbd>Esc</kbd></dt><dd>Platzierung abbrechen</dd></div>
            <div><dt><kbd>Strg</kbd> + <kbd>0</kbd>/<kbd>+</kbd>/<kbd>-</kbd></dt><dd>Zoom</dd></div>
          </dl>
        </details>
        <section v-if="isDraft" class="filestead-sign-privacy-review">
          <h4>Datenschutz-Check</h4>
          <p class="filestead-sign-hint">
            Prüft manuell den vorhandenen PDF-Text auf strukturierte Kennungen.
            Der Check speichert keinen Dokumenttext und ersetzt keine Redaktion.
          </p>
          <button
            id="btn-privacy-review"
            type="button"
            :disabled="busy || reviewBusy"
            @click="runPrivacyReview"
          >
            {{ reviewBusy ? 'Prüfung läuft ...' : 'Jetzt prüfen' }}
          </button>

          <div v-if="privacyReview" class="filestead-sign-privacy-result">
            <p>
              <strong>{{ privacyReview.pages }}</strong> Seiten,
              <strong>{{ privacyReview.characters }}</strong> Textzeichen geprüft.
            </p>
            <p v-if="privacyReview.extraction.pages_without_text" class="filestead-sign-review-warning">
              {{ privacyReview.extraction.pages_without_text }} Seite(n) ohne Textschicht.
              Bildinhalte wurden nicht per OCR gelesen.
            </p>

            <template v-if="Object.keys(privacyReview.detected_counts).length">
              <h5>Regulär erkannt</h5>
              <ul>
                <li v-for="[type, count] in Object.entries(privacyReview.detected_counts)" :key="type">
                  {{ privacyTypeLabel(type) }}: {{ count }}
                </li>
              </ul>
            </template>
            <p v-else>Keine unterstützte strukturierte Kennung regulär erkannt.</p>

            <template v-if="privacyReview.review_candidates.length">
              <h5>Manuell prüfen</h5>
              <ul>
                <li
                  v-for="candidate in privacyReview.review_candidates"
                  :key="`${candidate.page}-${candidate.start}-${candidate.end}-${candidate.type}`"
                  class="filestead-sign-review-warning"
                >
                  Seite {{ candidate.page }}: {{ privacyTypeLabel(candidate.type) }}
                  ({{ candidate.reasons.map(reviewReasonLabel).join(', ') }})
                </li>
              </ul>
            </template>
            <p v-else class="filestead-sign-review-ok">
              Keine prüfzifferngestützte OCR-Auffälligkeit gefunden.
            </p>
            <small>
              Namen, Anschriften, Bildseiten und rechtliche Zulässigkeit sind nicht
              Gegenstand dieses Checks.
            </small>
          </div>
        </section>
        <section v-if="completionProof" class="filestead-sign-timeline" aria-labelledby="filestead-sign-timeline-title">
          <h4 id="filestead-sign-timeline-title">Verlauf</h4>
          <ol>
            <li v-for="(event, index) in completionProof.timeline" :key="`${event.action}-${event.at}-${index}`">
              <span>{{ timelineLabel(event.action) }}</span>
              <time :datetime="event.at">{{ formatEvidenceTime(event.at) }}</time>
            </li>
          </ol>
        </section>
      </aside>

      <div
        ref="viewerShell"
        class="filestead-sign-viewer"
        :data-zoom="scale"
        :class="{
          'filestead-sign-pan-enabled': !placementKind,
          'filestead-sign-panning': isPanning,
        }"
        @pointerdown="startDocumentPan"
        @pointermove="moveDocumentPan"
        @pointerup="endDocumentPan"
        @pointercancel="endDocumentPan"
        @click.capture="suppressPanClick"
      >
        <PDFElements
          ref="pdfRef"
          :key="viewerKey"
          :init-files="[contentUrl(doc.id)]"
          :init-file-names="[doc.original_path.split('/').pop() || 'document.pdf']"
          :initial-scale="scale"
          :read-only="!isDraft"
          :emit-object-click="isDraft"
          width="100%"
          height="100%"
          @pdf-elements:end-init="onEndInit"
          @pdf-elements:adding-ended="onAddingEnded"
          @pdf-elements:object-click="selectField"
          @pdf-elements:delete-object="onObjectDeleted"
        >
          <template #custom="{ object }">
            <div
              class="filestead-sign-field"
              :style="{ background: signerColor((object as any).signerId) + '59', borderColor: signerColor((object as any).signerId) }"
            >
              <span>{{ object.label }}</span>
              <small>{{ signerLabel((object as any).signerId) }}</small>
            </div>
          </template>
        </PDFElements>
      </div>
    </div>
  </div>
</template>
