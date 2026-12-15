<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  apiGet,
  apiJson,
  apiUpload,
  type Envelope,
  type InboxItem,
  type RetentionOverview,
  type RetentionPurgeResult,
} from '../api'
import { envelopeStatusLabel } from '../status'

interface ValidationReport {
  valid: boolean
  signatures: Array<{ field: string; intact: boolean; valid: boolean; trusted: boolean; bottom_line: boolean }>
}

const emit = defineEmits<{ open: [id: number]; sign: [item: InboxItem] }>()

const envelopes = ref<Envelope[]>([])
const inbox = ref<InboxItem[]>([])
const title = ref('')
const error = ref('')
const loading = ref(false)
const retention = ref<RetentionOverview | null>(null)
const retentionError = ref('')
const retentionNotice = ref('')
const retentionBusy = ref(false)
const selectedRetentionIds = ref<number[]>([])
const purgeConfirmed = ref(false)

// Masthead tally: counted from the register that is already loaded, so the
// header states the state of the register without a second request.
const tally = computed(() => {
  const by = (s: string) => envelopes.value.filter((e) => e.status === s).length
  return { draft: by('draft'), out: by('out'), done: by('done') }
})

async function load() {
  error.value = ''
  try {
    const [loadedEnvelopes, loadedInbox, loadedRetention] = await Promise.all([
      apiGet<Envelope[]>('/envelopes'),
      apiGet<InboxItem[]>('/inbox'),
      apiGet<RetentionOverview>('/retention'),
    ])
    envelopes.value = loadedEnvelopes
    inbox.value = loadedInbox
    setRetention(loadedRetention)
  } catch (e) {
    error.value = `Vorgänge konnten nicht geladen werden (${e}).`
  }
}

function setRetention(overview: RetentionOverview) {
  retention.value = overview
  selectedRetentionIds.value = overview.candidates.map((candidate) => candidate.id)
  purgeConfirmed.value = false
}

async function saveRetentionPolicy() {
  if (!retention.value || retentionBusy.value) return
  retentionBusy.value = true
  retentionError.value = ''
  retentionNotice.value = ''
  try {
    const policy = retention.value.policy
    setRetention(
      await apiJson<RetentionOverview>('PUT', '/retention/policy', {
        draft_days: policy.draft_days,
        terminal_days: policy.terminal_days,
        ledger_days: policy.ledger_days,
        auto_purge: policy.auto_purge,
        delete_files: policy.delete_files,
      }),
    )
    retentionNotice.value = 'Aufbewahrungsregeln gespeichert.'
  } catch (e) {
    retentionError.value = `Regeln konnten nicht gespeichert werden (${e}).`
  } finally {
    retentionBusy.value = false
  }
}

async function purgeSelected() {
  if (
    !retention.value ||
    retentionBusy.value ||
    !purgeConfirmed.value ||
    selectedRetentionIds.value.length === 0
  ) {
    return
  }
  retentionBusy.value = true
  retentionError.value = ''
  retentionNotice.value = ''
  try {
    const result = await apiJson<RetentionPurgeResult>('POST', '/retention/purge', {
      envelope_ids: selectedRetentionIds.value,
      confirmation: 'DELETE_ELIGIBLE',
    })
    const deleted = new Set(result.deleted_ids)
    envelopes.value = envelopes.value.filter((envelope) => !deleted.has(envelope.id))
    setRetention(result.overview)
    retentionNotice.value = result.failed_ids.length
      ? `${result.deleted_ids.length} Vorgang/Vorgänge bereinigt, ${result.failed_ids.length} fehlgeschlagen.`
      : `${result.deleted_ids.length} Vorgang/Vorgänge bereinigt.`
  } catch (e) {
    retentionError.value = `Bereinigung fehlgeschlagen (${e}).`
  } finally {
    retentionBusy.value = false
  }
}

function formatDate(value: string | null): string {
  if (!value) return 'noch nie'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime())
    ? value
    : new Intl.DateTimeFormat('de-DE', {
        dateStyle: 'medium',
        timeStyle: 'short',
      }).format(parsed)
}

async function create() {
  if (!title.value.trim() || loading.value) return
  loading.value = true
  error.value = ''
  try {
    const created = await apiJson<Envelope>('POST', '/envelopes', { title: title.value.trim() })
    title.value = ''
    emit('open', created.id)
  } catch (e) {
    error.value = `Anlegen fehlgeschlagen (${e}).`
  } finally {
    loading.value = false
  }
}

const validation = ref<ValidationReport | null>(null)
const validationError = ref('')
const validating = ref(false)

async function onValidatePick(ev: Event) {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  validating.value = true
  validation.value = null
  validationError.value = ''
  try {
    validation.value = await apiUpload<ValidationReport>('/validate', file)
  } catch (e) {
    validationError.value = `Prüfung fehlgeschlagen (${e}).`
  } finally {
    validating.value = false
    input.value = ''
  }
}

onMounted(load)
</script>

<template>
  <div class="cs-page">
    <header class="cs-masthead">
      <div class="cs-masthead-mark">
        <span class="cs-emblem" aria-hidden="true"></span>
        <div>
          <p class="cs-eyebrow">Elektronische Signatur &middot; Urkunden &amp; Verträge</p>
          <h2>Filestead Sign</h2>
        </div>
      </div>
      <dl class="cs-tally">
        <div><dt>Entwürfe</dt><dd class="cs-num">{{ tally.draft }}</dd></div>
        <div><dt>Im Umlauf</dt><dd class="cs-num" data-state="out">{{ tally.out }}</dd></div>
        <div><dt>Besiegelt</dt><dd class="cs-num" data-state="done">{{ tally.done }}</dd></div>
      </dl>
    </header>

    <section v-if="inbox.length" class="cs-desk">
      <h3 class="cs-sectiontitle">Auf deinem Tisch</h3>
      <ul class="cs-tasklist">
        <li v-for="task in inbox" :key="task.signer_id" class="cs-task">
          <span class="cs-task-wax" aria-hidden="true"></span>
          <div>
            <strong>{{ task.title }}</strong>
            <small>von {{ task.owner }} &middot; {{ task.field_count }} Feld(er)</small>
          </div>
          <button type="button" class="filestead-sign-primary" @click="emit('sign', task)">
            Jetzt unterschreiben
          </button>
        </li>
      </ul>
    </section>

    <section class="cs-sheet">
      <form class="filestead-sign-create" @submit.prevent="create">
        <span class="cs-createfield">
          <label for="filestead-sign-new-title">Neuer Vorgang</label>
          <input
            id="filestead-sign-new-title"
            v-model="title"
            type="text"
            maxlength="200"
            placeholder="Titel eintragen"
          />
        </span>
        <button
          id="filestead-sign-create-btn"
          type="submit"
          class="cs-btn-ink"
          :disabled="loading || !title.trim()"
        >
          Anlegen
        </button>
      </form>

      <p v-if="error" class="filestead-sign-error">{{ error }}</p>

      <table class="filestead-sign-list">
        <thead>
          <tr>
            <th>Nr.</th>
            <th>Titel</th>
            <th>Status</th>
            <th>Erstellt von</th>
            <th>Erstellt am</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="e in envelopes"
            :key="e.id"
            class="filestead-sign-row"
            role="button"
            tabindex="0"
            :aria-label="`${e.title}, ${envelopeStatusLabel(e.status)} öffnen`"
            @click="emit('open', e.id)"
            @keydown.enter="emit('open', e.id)"
            @keydown.space.prevent="emit('open', e.id)"
          >
            <td>{{ e.id }}</td>
            <td>{{ e.title }}</td>
            <td><span class="cs-stamp" :data-status="e.status">{{ envelopeStatusLabel(e.status) }}</span></td>
            <td>{{ e.created_by }}</td>
            <td>{{ e.created_at }}</td>
          </tr>
          <tr v-if="!envelopes.length && !error">
            <td class="filestead-sign-empty" colspan="5">Das Register ist noch leer</td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="cs-sheet cs-sheet-quiet filestead-sign-validate-wrap">
      <div class="filestead-sign-validate">
        <h3>Signatur prüfen</h3>
        <p class="filestead-sign-hint">
          Ein signiertes PDF auswählen, um die Filestead Sign-Signaturen kryptografisch
          zu prüfen.
        </p>
        <input id="filestead-sign-validate-input" type="file" accept="application/pdf" :disabled="validating" @change="onValidatePick" />
        <p v-if="validationError" class="filestead-sign-error">{{ validationError }}</p>
        <div v-if="validation" class="filestead-sign-validate-result">
          <div v-if="validation.valid" class="cs-seal" data-kind="valid" aria-hidden="true"></div>
          <div class="cs-verdict">
            <p :class="validation.valid ? 'filestead-sign-valid' : 'filestead-sign-error'">
              {{ validation.valid
                ? `Gültig: ${validation.signatures.length} Signatur(en), Dokument unverändert.`
                : validation.signatures.length
                  ? 'Achtung: mindestens eine Signatur ist NICHT gültig.'
                  : 'Keine Signaturen gefunden.' }}
            </p>
            <ul>
              <li v-for="s in validation.signatures" :key="s.field">
                <code>{{ s.field }}</code>:
                {{ s.bottom_line ? 'gültig' : `ungültig (intact=${s.intact}, trusted=${s.trusted})` }}
              </li>
            </ul>
          </div>
        </div>
      </div>
    </section>

    <section v-if="retention" class="cs-sheet cs-sheet-quiet filestead-sign-retention">
      <details>
        <summary>
          <span>
            <strong>Aufbewahrung &amp; Löschung</strong>
            <small>{{ retention.candidate_count }} Vorgang/Vorgänge zur Bereinigung vorgemerkt</small>
          </span>
        </summary>

        <div class="filestead-sign-retention-grid">
          <form class="filestead-sign-retention-policy" @submit.prevent="saveRetentionPolicy">
            <h3>Aufbewahrungsregeln</h3>
            <label>
              Entwürfe aufbewahren
              <span><input v-model.number="retention.policy.draft_days" type="number" min="1" max="3650" /> Tage</span>
            </label>
            <label>
              Abgeschlossene, abgelehnte und zurückgezogene Vorgänge
              <span><input v-model.number="retention.policy.terminal_days" type="number" min="1" max="3650" /> Tage</span>
            </label>
            <label>
              Normales Löschprotokoll aufbewahren
              <span><input v-model.number="retention.policy.ledger_days" type="number" min="1" max="3650" /> Tage</span>
            </label>
            <label class="filestead-sign-check">
              <input v-model="retention.policy.delete_files" type="checkbox" />
              Zugehörige Dateien über Nextcloud löschen
            </label>
            <label class="filestead-sign-check">
              <input v-model="retention.policy.auto_purge" type="checkbox" />
              Automatische Bereinigung aktivieren
            </label>
            <p class="filestead-sign-hint">
              Vorgänge im Umlauf werden niemals durch diese Regeln gelöscht.
              Speicherorte absichtlich behaltener Dateien verfallen nicht mit dem
              normalen Löschprotokoll.
              Letzter Lauf: {{ formatDate(retention.policy.last_run_at) }}
            </p>
            <button type="submit" class="cs-btn-ink" :disabled="retentionBusy">
              Regeln speichern
            </button>
          </form>

          <div class="filestead-sign-retention-preview">
            <h3>Vorschau</h3>
            <p class="filestead-sign-hint">{{ retention.nextcloud_notice }}</p>
            <table v-if="retention.candidates.length">
              <thead>
                <tr><th></th><th>Vorgang</th><th>Status</th><th>Letzte Änderung</th><th>Dateien</th></tr>
              </thead>
              <tbody>
                <tr v-for="candidate in retention.candidates" :key="candidate.id">
                  <td>
                    <input
                      v-model="selectedRetentionIds"
                      type="checkbox"
                      :value="candidate.id"
                      :aria-label="`${candidate.title} zur Bereinigung auswählen`"
                    />
                  </td>
                  <td>{{ candidate.title }}</td>
                  <td>{{ envelopeStatusLabel(candidate.status) }}</td>
                  <td>{{ formatDate(candidate.updated_at) }}</td>
                  <td>{{ candidate.file_count }}</td>
                </tr>
              </tbody>
            </table>
            <p v-else class="filestead-sign-empty">Nach den aktuellen Regeln ist nichts zu bereinigen.</p>

            <label v-if="retention.candidates.length" class="filestead-sign-check filestead-sign-confirm">
              <input v-model="purgeConfirmed" type="checkbox" />
              Ich habe die Vorschau geprüft und möchte die ausgewählten Vorgänge bereinigen.
            </label>
            <button
              v-if="retention.candidates.length"
              id="filestead-sign-retention-purge"
              type="button"
              class="filestead-sign-danger"
              :disabled="retentionBusy || !purgeConfirmed || !selectedRetentionIds.length"
              @click="purgeSelected"
            >
              Ausgewählte bereinigen
            </button>
          </div>
        </div>

        <p v-if="retentionError" class="filestead-sign-error">{{ retentionError }}</p>
        <p v-if="retentionNotice" class="filestead-sign-valid">{{ retentionNotice }}</p>

        <div v-if="retention.events.length" class="filestead-sign-retention-log">
          <h3>Löschprotokoll</h3>
          <p class="filestead-sign-hint">
            Das Protokoll enthält bewusst keine Titel oder Kontaktdaten. Wurden Dateien
            absichtlich behalten, wird ihr minimaler Speicherort festgehalten. Bei
            verwalteten Vorgängen umfasst der Ordner auch frühere Signaturrunden.
          </p>
          <table>
            <thead>
              <tr><th>Zeit</th><th>Vorgang</th><th>Auslöser</th><th>Ergebnis</th><th>Dateien</th></tr>
            </thead>
            <tbody>
              <tr v-for="event in retention.events" :key="event.id">
                <td>{{ formatDate(event.at) }}</td>
                <td>#{{ event.envelope_id }}</td>
                <td>{{ event.trigger === 'automatic' ? 'Automatisch' : 'Manuell' }}</td>
                <td>{{ event.result === 'deleted' ? 'Gelöscht' : event.result === 'failed' ? 'Fehlgeschlagen' : 'Übersprungen' }}</td>
                <td>
                  {{ event.file_disposition === 'kept' ? 'Behalten' : `${event.file_count} an Nextcloud übergeben` }}
                  <ul v-if="event.kept_paths?.length" class="filestead-sign-kept-paths">
                    <li v-for="path in event.kept_paths" :key="path">{{ path }}</li>
                  </ul>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </details>
    </section>
  </div>
</template>
