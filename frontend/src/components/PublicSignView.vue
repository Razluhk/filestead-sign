<script setup lang="ts">
// Standalone page for EXTERNAL signers (phase 4): no Nextcloud session,
// the URL token is the credential. Mirrors SignView against the public
// /s/<token> endpoints.
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import PDFElements from '@libresign/pdf-elements'
import type { PDFElementObject, PDFElementsPublicApi } from '@libresign/pdf-elements'
import '@libresign/pdf-elements/dist/index.css'
import SignaturePad from 'signature_pad'
import { PROXY_BASE, browserTimeZone, type FieldRow } from '../api'
import { dbYToEditorY, pageHeightOf } from '../coords'
import { signatureImageError } from '../signatureImage'
import { DEFAULT_HAND_STYLE, INK_COLOR } from '../signatureStyles'
import TypedSignature from './TypedSignature.vue'

const props = defineProps<{ token: string }>()

interface PublicData {
  title: string
  owner: string
  status: string
  signer_status: string
  display_name: string
  my_turn: boolean
  page_sizes: [number, number][] | null
  fields: FieldRow[]
  signer_id: number
  verification_required: boolean
  email_verified: boolean
  masked_email: string
  turn_ready: boolean
}

const base = `${PROXY_BASE}/s/${encodeURIComponent(props.token)}`

const data = ref<PublicData | null>(null)
const fatal = ref('')
const error = ref('')
const busy = ref(false)
const finished = ref<'signed' | 'declined' | null>(null)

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
const imageInput = ref<HTMLInputElement | null>(null)
const consent = ref(false)
const verificationCode = ref('')
const verificationSent = ref(false)
const verificationBusy = ref(false)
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
  return pageHeightOf(data.value?.page_sizes ?? null, page)
}

// The preview is drawn in the proportions of the box that was actually
// placed for this signer, so what they approve is what lands on the page.
const mySignatureField = computed<FieldRow | null>(() => {
  const fields = data.value?.fields ?? []
  return (
    fields.find((f) => f.signer_id === data.value?.signer_id && f.kind === 'signature') ?? null
  )
})

function dbFieldToObject(f: FieldRow): PDFElementObject & { pageIndex: number } {
  const mine = f.signer_id === data.value?.signer_id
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
    const res = await fetch(`${base}/data`)
    if (res.status === 404) throw new Error('Dieser Link ist ungültig.')
    if (res.status === 410) throw new Error('Dieser Link ist abgelaufen.')
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    data.value = await res.json()
    pendingRestore.value = (data.value?.fields ?? []).map(dbFieldToObject)
    viewerKey.value += 1
  } catch (e) {
    fatal.value = e instanceof Error ? e.message : String(e)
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

function clearTransientInputs() {
  clearPad()
  typedName.value = ''
  typedStyle.value = DEFAULT_HAND_STYLE
  imageData.value = null
  declineReason.value = ''
  declining.value = false
  consent.value = false
  if (imageInput.value) imageInput.value.value = ''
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

async function post(path: string, body: unknown): Promise<Response> {
  return fetch(`${base}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

async function requestVerificationCode() {
  verificationBusy.value = true
  error.value = ''
  try {
    const res = await post('/verification/request', {})
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    verificationSent.value = true
  } catch (e) {
    error.value = `Bestätigungscode konnte nicht gesendet werden (${e}).`
  } finally {
    verificationBusy.value = false
  }
}

async function confirmVerificationCode() {
  if (!/^\d{6}$/.test(verificationCode.value)) {
    error.value = 'Bitte den sechsstelligen Code eingeben.'
    return
  }
  verificationBusy.value = true
  error.value = ''
  try {
    const res = await post('/verification/confirm', { code: verificationCode.value })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const result = await res.json()
    verificationCode.value = ''
    if (!result.path) throw new Error('Bestätigter Signaturlink fehlt')
    window.location.replace(result.path)
  } catch (e) {
    error.value = `Bestätigung fehlgeschlagen (${e}).`
  } finally {
    verificationBusy.value = false
  }
}

async function submit() {
  error.value = ''
  if (!consent.value) {
    error.value = 'Bitte bestätige zuerst die Zustimmung zur elektronischen Signatur.'
    return
  }
  const payload: Record<string, unknown> = { appearance: mode.value, consent: true }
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
    const res = await post('/sign', payload)
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const result = await res.json()
    clearTransientInputs()
    if (result.receipt_path) {
      window.location.assign(result.receipt_path)
    } else {
      finished.value = 'signed'
    }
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
    const res = await post('/decline', { reason: declineReason.value.trim() || null })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    clearTransientInputs()
    finished.value = 'declined'
  } catch (e) {
    error.value = `Ablehnen fehlgeschlagen (${e}).`
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  await load()
  await nextTick()
  initPad()
})

onBeforeUnmount(() => {
  clearTransientInputs()
  pad?.off()
  clearTimeout(restoreTimer)
})
</script>

<template>
  <div class="filestead-sign-app filestead-sign-public">
    <div v-if="fatal" class="filestead-sign-publicmsg">
      <h2>Filestead Sign</h2>
      <p class="filestead-sign-error">{{ fatal }}</p>
    </div>

    <div v-else-if="finished" class="filestead-sign-publicmsg">
      <template v-if="finished === 'signed'">
        <div class="cs-seal" aria-hidden="true"></div>
        <span class="cs-sealcaption">Versiegelt</span>
      </template>
      <h2>Filestead Sign</h2>
      <p v-if="finished === 'signed'">
        Vielen Dank, {{ data?.display_name }}! Deine Unterschrift wurde
        aufgebracht und das Dokument kryptografisch versiegelt.
      </p>
      <p v-else>Du hast die Unterschrift abgelehnt. Der Absender wurde informiert.</p>
    </div>

    <template v-else-if="data">
      <div class="filestead-sign-toolbar">
        <h3>
          {{ data.title }}
          <span class="filestead-sign-status">von {{ data.owner }}</span>
        </h3>
      </div>

      <section
        v-if="data.verification_required && !data.email_verified && data.turn_ready"
        class="filestead-sign-verification"
        aria-labelledby="filestead-sign-verification-title"
      >
        <h4 id="filestead-sign-verification-title">E-Mail-Adresse bestätigen</h4>
        <p>
          Bevor das Dokument angezeigt wird, bestätigen wir die hinterlegte Adresse
          <strong>{{ data.masked_email }}</strong>.
        </p>
        <button
          id="btn-request-verification"
          type="button"
          :disabled="verificationBusy"
          @click="requestVerificationCode"
        >
          {{ verificationSent ? 'Code erneut senden' : 'Bestätigungscode senden' }}
        </button>
        <form v-if="verificationSent" @submit.prevent="confirmVerificationCode">
          <label for="filestead-sign-verification-code">Sechsstelliger Code</label>
          <input
            id="filestead-sign-verification-code"
            v-model="verificationCode"
            inputmode="numeric"
            autocomplete="one-time-code"
            maxlength="6"
            pattern="[0-9]{6}"
          />
          <button
            id="btn-confirm-verification"
            type="submit"
            :disabled="verificationBusy || verificationCode.length !== 6"
          >
            E-Mail bestätigen
          </button>
        </form>
        <p class="filestead-sign-hint">
          Der Code ist zehn Minuten gültig. Ein neuer Signaturlink erfordert eine neue
          Bestätigung.
        </p>
      </section>

      <div v-else-if="!data.my_turn" class="cs-notice">
        <p v-if="data.signer_status === 'signed'">Du hast bereits unterschrieben.</p>
        <p v-else-if="data.status !== 'out'">Dieser Vorgang ist nicht mehr aktiv ({{ data.status }}).</p>
        <p v-else>Du bist noch nicht an der Reihe. Bitte später erneut öffnen.</p>
      </div>

      <p v-if="error" class="filestead-sign-error">{{ error }}</p>

      <div v-if="data.email_verified" class="filestead-sign-editor">
        <aside v-if="data.my_turn" class="filestead-sign-side">
          <h4>Deine Unterschrift, {{ data.display_name }}</h4>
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
            <input ref="imageInput" type="file" accept="image/png" @change="onImagePick" />
            <img v-if="imageData" :src="imageData" class="filestead-sign-imgpreview" alt="Unterschrift" />
          </div>
          <label class="filestead-sign-consent">
            <input v-model="consent" type="checkbox" />
            <span>
              Ich habe das Dokument geprüft und stimme zu, es mit der oben gewählten
              Darstellung als einfache elektronische Signatur (SES) zu unterschreiben.
            </span>
          </label>
          <button
            id="btn-public-sign"
            type="button"
            class="filestead-sign-primary"
            :disabled="busy || !viewerReady || !consent"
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
              <button id="btn-public-decline" type="button" :disabled="busy || !viewerReady" @click="submitDecline">
                Ablehnen bestätigen
              </button>
            </template>
          </div>
          <p class="filestead-sign-hint">
            Die Unterschrift wird sichtbar eingefügt und das Dokument kryptografisch versiegelt.
            Filestead Sign stellt keine AES oder QES bereit. Ob die Signatur rechtlich geeignet ist,
            hängt vom Dokument und den geltenden Formvorschriften ab.
          </p>
        </aside>

        <div class="filestead-sign-viewer">
          <PDFElements
            ref="pdfRef"
            :key="viewerKey"
            :init-files="[`${base}/content`]"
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
    </template>
  </div>
</template>
