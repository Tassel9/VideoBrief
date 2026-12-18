<script setup>
import { computed, ref, watch } from 'vue'
import { Captions, RotateCcw, Search, VideoOff, X, ListVideo } from '@lucide/vue'
import ChapterCover from './ChapterCover.vue'
import { reportEvidence, formatEvidenceTime, activeTimestamp } from './evidence'

const props = defineProps({ state: { type: Object, required: true }, demo: Object })
const emit = defineEmits(['search', 'retry', 'error', 'message'])
const player = ref(null)
const frame = ref(null)
const position = ref(-1)
const source = computed(() => props.demo?.hits ?? reportEvidence(props.state.content))
const searchMode = computed(() => Boolean(props.state.evidenceResults.length || props.state.evidenceError))
const hits = computed(() => searchMode.value ? props.state.evidenceResults : source.value)
const current = computed(() => activeTimestamp(props.demo ? source.value : hits.value, position.value))
const query = computed({
  get: () => props.state.evidenceQuery,
  set(value) {
    props.state.evidenceQuery = value
    props.state.evidenceResults = []
    props.state.evidenceError = ''
  }
})
watch(() => props.state.mediaId, () => { position.value = -1 })

function seek(seconds) {
  if (!Number.isFinite(seconds)) return
  if (props.demo) {
    position.value = seconds * 1000
  } else {
    const video = player.value
    if (!video) {
      emit('message', props.state.playbackLoading ? '正在载入原片，请稍后再试' : '原片不可用，请重新加载', true)
      return
    }
    if (!video.readyState) {
      video.addEventListener('loadedmetadata', () => {
        if (video === player.value) seek(seconds)
      }, { once: true })
      return
    }
    video.currentTime = Math.min(Math.max(0, seconds), Number.isFinite(video.duration) ? Math.max(0, video.duration - 0.1) : seconds)
    video.play().catch(() => {})
  }
  frame.value?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
}
defineExpose({ seek })
</script>

<template>
  <aside class="source-column">
    <div class="player" ref="frame">
      <template v-if="demo">
        <ChapterCover :media-id="demo.id" :step="current?.step || 0" />
        <div class="sample-frame">
          <span><Captions /> 示例课件</span>
          <button v-if="current" @click="position = -1"><RotateCcw /> 返回封面</button>
        </div>
      </template>
      <video v-else-if="state.playbackUrl" ref="player" :src="state.playbackUrl"
        controls playsinline preload="metadata" @error="emit('error')"
        @timeupdate="position = $event.target.currentTime * 1000"></video>
      <div v-else class="video-error">
        <VideoOff />
        {{ state.playbackLoading ? '正在加载原片…' : state.playbackError || '原片暂不可用' }}
        <button v-if="!state.playbackLoading" class="btn" @click="emit('retry')">重新加载</button>
      </div>
    </div>
    <section class="evidence">
      <h2><ListVideo /> {{ searchMode ? '检索结果' : '时间戳证据' }} <small>{{ hits.length }}</small></h2>
      <form class="search" @submit.prevent="emit('search')">
        <Search />
        <input v-model="query" :disabled="state.evidenceLoading" maxlength="500" aria-label="检索视频证据"
          placeholder="搜索画面文字或语音内容" />
        <button v-if="query && !state.evidenceLoading" type="button" aria-label="清空检索" @click="query = ''"><X /></button>
        <button class="search-go" :disabled="!query.trim() || state.evidenceLoading">{{ state.evidenceLoading ? '检索中' : '检索' }}</button>
      </form>
      <p v-if="state.evidenceError" class="hint" role="status">{{ state.evidenceError }}</p>
      <p v-else-if="!hits.length" class="hint">报告生成后，可从这里跳转到对应的原片片段。</p>
      <div v-else class="timeline">
        <button v-for="(hit, index) in hits" :key="hit.startMs + '-' + index" class="cue"
          :class="{ selected: current?.startMs === hit.startMs }" @click="seek(hit.startMs / 1000)">
          <time>{{ formatEvidenceTime(hit.startMs) }}</time>
          <span :title="hit.snippet">{{ hit.label || hit.snippet }}</span>
          <small>{{ hit.source }}</small>
        </button>
      </div>
    </section>
  </aside>
</template>
