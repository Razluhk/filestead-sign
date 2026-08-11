<script setup lang="ts">
import { onMounted, ref } from 'vue'
import PDFElements from '@libresign/pdf-elements'
import '@libresign/pdf-elements/dist/index.css'
import { PROXY_BASE } from '../api'

const props = defineProps<{ token: string }>()

interface ReceiptData {
  title: string
  owner: string
  status: string
  completed: boolean
  remaining_signers: number
  display_name: string
  signed_at: string | null
  appearance: string | null
  signature_level: 'SES'
  receipt_expires_at: string
  final_document_available: boolean
}

const base = `${PROXY_BASE}/s/receipt/${encodeURIComponent(props.token)}`
const receipt = ref<ReceiptData | null>(null)
const fatal = ref('')
const busy = ref(false)
const viewerKey = ref(0)

function formatTime(value: string | null): string {
  if (!value) return 'Nicht verfügbar'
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

async function load() {
  busy.value = true
  fatal.value = ''
  try {
    const response = await fetch(`${base}/data`)
    if (response.status === 404) throw new Error('Dieser Beleglink ist ungültig oder wurde gesperrt.')
    if (response.status === 410) throw new Error('Dieser Beleglink ist abgelaufen.')
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const previousCompleted = receipt.value?.completed
    receipt.value = await response.json()
    if (!previousCompleted && receipt.value?.completed) viewerKey.value += 1
  } catch (error) {
    fatal.value = error instanceof Error ? error.message : String(error)
  } finally {
    busy.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="certisign-app certisign-public certisign-receipt-page">
    <main v-if="fatal" class="certisign-publicmsg">
      <h2>CertiSign</h2>
      <p class="certisign-error">{{ fatal }}</p>
    </main>

    <template v-else-if="receipt">
      <section class="certisign-receipt-card" aria-labelledby="certisign-receipt-title">
        <div class="certisign-completion-lead">
          <span class="certisign-completion-seal" aria-hidden="true">✓</span>
          <div>
            <p class="certisign-completion-kicker">Dein Signaturbeleg</p>
            <h1 id="certisign-receipt-title">Unterschrift erfolgreich angebracht</h1>
            <p>
              {{ receipt.display_name }}, deine elektronische Unterschrift wurde am
              {{ formatTime(receipt.signed_at) }} gespeichert.
            </p>
          </div>
        </div>

        <dl class="certisign-proof-grid">
          <div>
            <dt>Dokument</dt>
            <dd>{{ receipt.title }}</dd>
          </div>
          <div>
            <dt>Signaturart</dt>
            <dd>{{ appearanceLabel(receipt.appearance) }}</dd>
          </div>
          <div>
            <dt>Signaturstufe</dt>
            <dd>Einfache elektronische Signatur (SES)</dd>
          </div>
          <div>
            <dt>Beleglink gültig bis</dt>
            <dd>{{ formatTime(receipt.receipt_expires_at) }}</dd>
          </div>
        </dl>

        <div v-if="receipt.completed" class="certisign-receipt-state" data-state="complete">
          <strong>Der Vorgang ist vollständig abgeschlossen.</strong>
          <span>Alle vorgesehenen Personen haben unterschrieben.</span>
        </div>
        <div v-else class="certisign-receipt-state" data-state="waiting">
          <strong>Deine Unterschrift ist abgeschlossen.</strong>
          <span>
            Der Vorgang wartet noch auf {{ receipt.remaining_signers }}
            weitere Unterschrift{{ receipt.remaining_signers === 1 ? '' : 'en' }}.
          </span>
        </div>

        <div class="certisign-receipt-actions">
          <a
            id="certisign-receipt-proof"
            class="certisign-toolbar-link"
            :href="`${base}/proof`"
            download="certisign-signaturbeleg.json"
          >
            Signaturbeleg herunterladen
          </a>
          <a
            v-if="receipt.final_document_available"
            id="certisign-receipt-pdf"
            class="certisign-toolbar-link certisign-primary"
            :href="`${base}/content`"
            download="certisign-signiert.pdf"
          >
            Signiertes PDF herunterladen
          </a>
          <button v-else type="button" :disabled="busy" @click="load">
            {{ busy ? 'Status wird geprüft ...' : 'Status aktualisieren' }}
          </button>
        </div>

        <p class="certisign-proof-note">
          Dieser Link ist ausschließlich lesend und kann nicht erneut unterschreiben.
          Er enthält keine IP-Adresse oder Browserkennung. Der Absender kann ihn vor
          Ablauf sperren.
        </p>
      </section>

      <section
        v-if="receipt.final_document_available"
        class="certisign-receipt-document"
        aria-label="Endgültiges signiertes Dokument"
      >
        <PDFElements
          :key="viewerKey"
          :init-files="[`${base}/content`]"
          :initial-scale="1"
          :read-only="true"
          width="100%"
          height="100%"
        />
      </section>
    </template>
  </div>
</template>
