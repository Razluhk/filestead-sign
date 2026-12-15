<script setup lang="ts">
// The "Tippen" tab: name, handwriting face, and a preview in the real
// proportions of the signature field this signer is about to fill. The
// preview mirrors backend/filestead_sign/core/signature_render.py - same faces,
// same one-line-never-wraps rule, same hairline and meta line - so what is
// shown here is what the PDF gets.
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { HAND_STYLES, SIGNATURE_CAPTION, fitFontSize, handStyle } from '../signatureStyles'

const props = withDefaults(
  defineProps<{
    modelValue: string
    styleKey: string
    fieldWidth?: number
    fieldHeight?: number
    caption?: string
  }>(),
  { fieldWidth: 180, fieldHeight: 60, caption: SIGNATURE_CAPTION },
)

const emit = defineEmits<{
  'update:modelValue': [string]
  'update:styleKey': [string]
}>()

// Reference size for measuring: large enough that rounding in the layout
// engine does not distort the ratio we scale by.
const REFERENCE_PX = 200

const zoneEl = ref<HTMLElement | null>(null)
const rulerEl = ref<HTMLElement | null>(null)
const fontPx = ref(0)
let observer: ResizeObserver | null = null

const trimmed = computed(() => props.modelValue.trim())
const face = computed(() => handStyle(props.styleKey))
const aspect = computed(() => `${props.fieldWidth} / ${props.fieldHeight}`)

// The block only carries a caption when the field is tall enough for it -
// same threshold as MIN_BLOCK_HEIGHT_PT in the renderer.
const showMeta = computed(() => Boolean(props.caption) && props.fieldHeight >= 24)

const metaLine = computed(() => `${props.caption} · Filestead Sign`)

async function refit() {
  const zone = zoneEl.value
  const ruler = rulerEl.value
  if (!zone || !ruler || !trimmed.value) {
    fontPx.value = 0
    return
  }
  // Measure against the real face, not the fallback: without this the first
  // paint sizes the name with the system font and then jumps.
  try {
    await document.fonts.load(`${face.value.weight} ${REFERENCE_PX}px "${face.value.family}"`)
  } catch {
    // Font loading is best effort; an unavailable face still measures, just
    // with the fallback, and the preview stays usable.
  }
  const measured = ruler.getBoundingClientRect()
  fontPx.value = fitFontSize(
    { width: measured.width, height: measured.height },
    REFERENCE_PX,
    zone.clientWidth,
    zone.clientHeight,
  )
}

watch(() => [props.modelValue, props.styleKey, props.fieldWidth, props.fieldHeight], refit)

onMounted(() => {
  refit()
  if (typeof ResizeObserver !== 'undefined' && zoneEl.value) {
    observer = new ResizeObserver(() => refit())
    observer.observe(zoneEl.value)
  }
})

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
})
</script>

<template>
  <div class="cs-typed">
    <input
      :value="modelValue"
      aria-label="Name für die Unterschrift"
      placeholder="Vor- und Nachname"
      maxlength="200"
      @input="emit('update:modelValue', ($event.target as HTMLInputElement).value)"
    />

    <p class="cs-typed-caption">Schreibhand</p>
    <!-- One sheet of trial signatures, not three separate cards: this is the
         scrap of paper you try a signature on before you commit to one. -->
    <div class="cs-handpicker" role="group" aria-label="Schreibschrift">
      <button
        v-for="option in HAND_STYLES"
        :key="option.key"
        type="button"
        class="cs-handpick"
        :class="{ active: option.key === styleKey }"
        :aria-pressed="option.key === styleKey"
        @click="emit('update:styleKey', option.key)"
      >
        <span
          class="cs-handpick-sample"
          :style="{ fontFamily: `'${option.family}', cursive`, fontWeight: option.weight }"
        >{{ trimmed || 'Name' }}</span>
        <span class="cs-handpick-label">{{ option.label }}</span>
      </button>
    </div>

    <p class="cs-typed-caption">Im Dokument</p>
    <div class="cs-sigpreview" :style="{ aspectRatio: aspect }">
      <div ref="zoneEl" class="cs-sigpreview-ink" :class="{ 'is-empty': !trimmed }">
        <span
          v-if="trimmed"
          :key="face.key"
          class="cs-sigpreview-name"
          :style="{
            fontFamily: `'${face.family}', cursive`,
            fontWeight: face.weight,
            fontSize: `${fontPx}px`,
          }"
        >{{ trimmed }}</span>
        <span v-else class="cs-sigpreview-empty">Noch keine Unterschrift eingetragen</span>
      </div>
      <div v-if="showMeta" class="cs-sigpreview-meta">{{ metaLine }}</div>
      <span
        ref="rulerEl"
        class="cs-sigpreview-ruler"
        aria-hidden="true"
        :style="{
          fontFamily: `'${face.family}', cursive`,
          fontWeight: face.weight,
          fontSize: `${REFERENCE_PX}px`,
        }"
      >{{ trimmed }}</span>
    </div>
    <p class="filestead-sign-hint">Maßstabsgetreu zum gesetzten Feld.</p>
  </div>
</template>
