<script setup lang="ts">
import { ref } from 'vue'
import EnvelopeList from './components/EnvelopeList.vue'
import EnvelopeDetail from './components/EnvelopeDetail.vue'
import SignView from './components/SignView.vue'
import type { InboxItem } from './api'

const currentId = ref<number | null>(null)
const signTask = ref<InboxItem | null>(null)

function finishSigning() {
  currentId.value = signTask.value?.envelope_id ?? null
  signTask.value = null
}
</script>

<template>
  <div class="filestead-sign-app">
    <SignView
      v-if="signTask"
      :key="signTask.signer_id"
      :item="signTask"
      @back="signTask = null"
      @done="finishSigning"
    />
    <EnvelopeDetail
      v-else-if="currentId !== null"
      :key="currentId"
      :envelope-id="currentId"
      @back="currentId = null"
      @sign="signTask = $event"
    />
    <EnvelopeList v-else @open="currentId = $event" @sign="signTask = $event" />
  </div>
</template>
