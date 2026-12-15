<script setup lang="ts">
// Signer view: read the current document state, see your fields, adopt a
// signature (draw / type / upload PNG) and sign. Read-only viewer; the
// restore logic mirrors EnvelopeDetail (kept duplicated on purpose until a
// composable refactor).
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import PDFElements from '@libresign/pdf-elements'
import type { PDFElementObject, PDFElementsPublicApi } from '@libresign/pdf-elements'
import '@libresign/pdf-elements/dist/index.css'
import SignaturePad from 'signature_pad'
import {
  apiGet,
  apiJson,
  browserTimeZone,
  contentUrl,
  type EnvelopeDetail,
  type FieldRow,
  type InboxItem,
} from '../api'
import { dbYToEditorY, pageHeightOf } from '../coords'
import { signatureImageError } from '../signatureImage'
import { DEFAULT_HAND_STYLE, INK_COLOR } from '../signatureStyles'
import TypedSignature from './TypedSignature.vue'

const props = defineProps<{ item: InboxItem }>()
const emit = defineEmits<{ back: []; done: [] }>()

const envelope = ref<EnvelopeDetail | null>(null)
const error = ref('')
const busy = ref(false)

const pdfRef = ref<PDFElementsPublicApi | null>(null)
const viewerKey = ref(0)
const viewerReady = ref(false)
const pendingRestore = ref<Array<PDFElementObject & { pageIndex: number }>>([])
let restoreAttempts = 0
// Held so leaving the view cancels the retry chain instead of letting it run
// on for up to 5s against a destroyed component instance.
let restoreTimer: ReturnType<typeof setTimeout> | undefined

const mode = ref<'drawn' | 'typed' | 'image'>('drawn')
const typedName = ref('')
const typedStyle = ref(DEFAULT_HAND_STYLE)
const imageData = ref<string | null>(null)
const declining = ref(false)
const declineReason = ref('')
const padCanvas = ref<HTMLCanvasElement | null>(null)
let pad: SignaturePad | null = null

const FIELD_LABELS: Record<string, string> = {
  signature: 'Unterschrift',
  initials: 'Initialen',
  date: 'Datum',
  text: 'Text',
  checkbox: 'Bestätigung',
}

const OWN_FIELD_LABELS: Record<string, string> = {
  signature: 'Hier unterschreibst du',
  initials: 'Deine Initialen',
  date: 'Signaturdatum',
  text: 'Dein Name',
  checkbox: 'Deine Bestätigung',
}

function pageHeight(page: number): number {
  return pageHeightOf(envelope.value?.documents?.[0]?.page_sizes ?? null, page)
}

// The preview is drawn in the proportions of the box that was actually
// placed for this signer, so what they approve is what lands on the page.
const mySignatureField = computed<FieldRow | null>(() => {
  const fields = envelope.value?.documents?.[0]?.fields ?? []
  return (
    fields.find((f) => f.signer_id === props.item.signer_id && f.kind === 'signature') ?? null
  )
})

function dbFieldToObject(f: FieldRow): PDFElementObject & { pageIndex: number } {
  const mine = f.signer_id === props.item.signer_id
  return {
    x: f.x,
    y: dbYToEditorY(pageHeight(f.page), f.y, f.h),
    width: f.w,
    height: f.h,
    label: mine ? (OWN_FIELD_LABELS[f.kind] ?? f.kind) : (FIELD_LABELS[f.kind] ?? f.kind),
    resizable: false,
    mine,
    pageIndex: f.page,
  }
}

async function load() {
  viewerReady.value = false
  try {
    envelope.value = await apiGet<EnvelopeDetail>(`/envelopes/${props.item.envelope_id}`)
    const doc = envelope.value.documents[0]
    pendingRestore.value = (doc?.fields ?? []).map(dbFieldToObject)
    viewerKey.value += 1
  } catch (e) {
    error.value = `Laden fehlgeschlagen (${e}).`
  }
}

function onEndInit() {
  restoreAttempts = 0
  tryRestore()
}

function tryRestore() {
  const pending = pendingRestore.value
  if (!pending.length) {
    viewerReady.value = true
    return
  }
  const failed: typeof pending = []
  for (const o of pending) {
    if (!pdfRef.value?.addObjectToPage(o, o.pageIndex, 0)) failed.push(o)
  }
  pendingRestore.value = failed
  if (failed.length && restoreAttempts++ < 20) {
    restoreTimer = setTimeout(tryRestore, 250)
  } else if (failed.length) {
    error.value = 'Die Signaturfelder konnten nicht vollständig geladen werden.'
  } else {
    viewerReady.value = true
  }
}

function initPad() {
  const canvas = padCanvas.value
  if (!canvas) return
  const ratio = Math.max(window.devicePixelRatio || 1, 1)
  canvas.width = canvas.offsetWidth * ratio
  canvas.height = canvas.offsetHeight * ratio
  canvas.getContext('2d')?.scale(ratio, ratio)
  // One ink for the whole app: a drawn and a typed signature on the same
  // document must not differ in colour.
  pad = new SignaturePad(canvas, { penColor: INK_COLOR })
}

function clearPad() {
  pad?.clear()
}

function onImagePick(ev: Event) {
  const file = (ev.target as HTMLInputElement).files?.[0]
  if (!file) return
  error.value = ''
  const validationError = signatureImageError(file)
  if (validationError) {
    error.value = validationError
    return
  }
  const reader = new FileReader()
  reader.onload = () => {
    imageData.value = String(reader.result)
  }
  reader.readAsDataURL(file)
}

async function submit() {
  error.value = ''
  const payload: Record<string, unknown> = { appearance: mode.value }
  // Lets a date field print the signer's own day instead of the server's.
  const zone = browserTimeZone()
  if (zone) payload.timezone = zone
  if (mode.value === 'typed') {
    if (!typedName.value.trim()) {
      error.value = 'Bitte deinen Namen eintippen.'
      return
    }
    payload.typed_name = typedName.value.trim()
    payload.typed_style = typedStyle.value
  } else if (mode.value === 'drawn') {
    if (!pad || pad.isEmpty()) {
      error.value = 'Bitte erst eine Unterschrift zeichnen.'
      return
    }
    payload.image_data = pad.toDataURL('image/png')
  } else {
    if (!imageData.value) {
      error.value = 'Bitte ein Unterschrift-Bild auswählen.'
      return
    }
    payload.image_data = imageData.value
  }
  busy.value = true
  try {
    await apiJson('POST', `/signers/${props.item.signer_id}/sign`, payload)
    emit('done')
  } catch (e) {
    error.value = `Signieren fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
  }
}

async function submitDecline() {
  busy.value = true
  error.value = ''
  try {
    await apiJson('POST', `/signers/${props.item.signer_id}/decline`, {
      reason: declineReason.value.trim() || null,
    })
    emit('done')
  } catch (e) {
    error.value = `Ablehnen fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  await load()
  initPad()
})

onBeforeUnmount(() => {
  pad?.off()
  clearTimeout(restoreTimer)
})
</script>

<template>
  <div class="filestead-sign-detail">
    <div class="filestead-sign-toolbar">
      <button type="button" @click="emit('back')">&larr; Zurück</button>
      <h3>
        {{ item.title }}
        <span class="filestead-sign-status">unterschreiben</span>
      </h3>
    </div>

    <p v-if="error" class="filestead-sign-error">{{ error }}</p>

    <div class="filestead-sign-editor">
      <aside class="filestead-sign-side">
        <h4>Deine Unterschrift</h4>
        <div class="filestead-sign-signtabs">
          <button type="button" :class="{ active: mode === 'drawn' }" @click="mode = 'drawn'">Zeichnen</button>
          <button type="button" :class="{ active: mode === 'typed' }" @click="mode = 'typed'">Tippen</button>
          <button type="button" :class="{ active: mode === 'image' }" @click="mode = 'image'">Bild</button>
        </div>

        <div v-show="mode === 'drawn'">
          <canvas ref="padCanvas" class="filestead-sign-pad"></canvas>
          <button type="button" @click="clearPad">Löschen</button>
        </div>
        <div v-show="mode === 'typed'">
          <TypedSignature
            v-model="typedName"
            v-model:style-key="typedStyle"
            :field-width="mySignatureField?.w ?? 180"
            :field-height="mySignatureField?.h ?? 60"
          />
        </div>
        <div v-show="mode === 'image'">
          <input type="file" accept="image/png" @change="onImagePick" />
          <img v-if="imageData" :src="imageData" class="filestead-sign-imgpreview" alt="Unterschrift" />
        </div>

        <button
          id="btn-sign-now"
          type="button"
          class="filestead-sign-primary"
          :disabled="busy || !viewerReady"
          @click="submit"
        >
          Dokument elektronisch unterschreiben
        </button>
        <div class="filestead-sign-declinebox">
          <button v-if="!declining" type="button" class="filestead-sign-x" :disabled="!viewerReady" @click="declining = true">
            Unterschrift ablehnen
          </button>
          <template v-else>
            <input v-model="declineReason" placeholder="Grund (optional)" maxlength="500" />
            <button type="button" :disabled="busy || !viewerReady" @click="submitDecline">Ablehnen bestätigen</button>
          </template>
        </div>
        <p class="filestead-sign-hint">
          Die Unterschrift wird sichtbar eingefügt und das Dokument
          kryptografisch versiegelt (SES-Niveau).
        </p>
      </aside>

      <div class="filestead-sign-viewer">
        <PDFElements
          v-if="envelope?.documents?.length"
          ref="pdfRef"
          :key="viewerKey"
          :init-files="[contentUrl(item.document_id)]"
          :initial-scale="1"
          :read-only="true"
          width="100%"
          height="100%"
          @pdf-elements:end-init="onEndInit"
        >
          <template #custom="{ object }">
            <div
              class="filestead-sign-field"
              :class="{ 'filestead-sign-field-mine': (object as any).mine }"
            >
              <span>{{ object.label }}</span>
            </div>
          </template>
        </PDFElements>
      </div>
    </div>
  </div>
</template>
