<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, errorMessage } from '../api'
import type { AnalysisRun, Artifact, Video, VideoContext } from '../types'
import { formatBytes, formatTime } from '../utils'
import { isTerminalStatus, nextPollDelay, shouldLoadContext } from '../polling'

const route = useRoute()
const router = useRouter()
const videoId = Number(route.params.id)
const video = ref<Video>()
const run = ref<AnalysisRun>()
const context = ref<VideoContext[]>([])
const artifact = ref<Artifact>()
const notice = ref('')
const starting = ref(false)
let timer: number | undefined
let controller: AbortController | undefined
let stopped = false
let retryAttempt = 0
let loadedContextVersion: string | undefined
let forceIdempotencyKey: string | undefined

const finished = computed(() => isTerminalStatus(run.value?.status))
const phaseLabel = computed(() => run.value?.currentPhase || video.value?.currentStep || '等待启动')

async function loadVideo(signal?: AbortSignal) {
  video.value = await api.video(videoId, signal)
}

async function startAnalysis(force = false) {
  starting.value = true
  notice.value = ''
  try {
    if (force && !forceIdempotencyKey) forceIdempotencyKey = crypto.randomUUID()
    const created = await api.createAnalysis(videoId, force, forceIdempotencyKey)
    if (force) forceIdempotencyKey = undefined
    await router.replace({ query: { runId: created.runId } })
    stopped = false
    await pollOnce()
  } catch (cause) {
    notice.value = errorMessage(cause)
  } finally {
    starting.value = false
  }
}

async function pollOnce(manual = false) {
  window.clearTimeout(timer)
  controller?.abort()
  const requestController = new AbortController()
  controller = requestController
  const runId = Number(route.query.runId)
  try {
    if (!runId) {
      stopped = true
      return
    }
    run.value = await api.analysis(videoId, runId, requestController.signal)
    if (shouldLoadContext(run.value.contextVersion, loadedContextVersion, manual)) {
      const freshContext = await api.context(videoId, 0, Number.MAX_SAFE_INTEGER, requestController.signal)
      context.value = freshContext
      loadedContextVersion = run.value.contextVersion
    }
    if (run.value.status === 'SUCCESS' && !artifact.value) {
      artifact.value = await api.artifact(videoId, runId, requestController.signal)
    }
    retryAttempt = 0
    stopped = finished.value
  } catch (cause) {
    if (requestController.signal.aborted) return
    notice.value = errorMessage(cause)
    const status = (cause as { response?: { status?: number } }).response?.status
    if (status === 403 || status === 404) stopped = true
    else retryAttempt++
  } finally {
    if (controller === requestController && !stopped) scheduleNext()
  }
}

function scheduleNext() {
  timer = window.setTimeout(() => void pollOnce(), nextPollDelay(retryAttempt))
}

async function refreshNow() {
  stopped = false
  await pollOnce(true)
}

async function retry() {
  if (!run.value) return
  await api.retryAnalysis(videoId, run.value.runId)
  notice.value = '已从最近成功 Checkpoint 提交恢复。'
  stopped = false
  artifact.value = undefined
  await pollOnce()
}

onMounted(async () => {
  await loadVideo()
  await pollOnce()
})
onBeforeUnmount(() => {
  stopped = true
  window.clearTimeout(timer)
  controller?.abort()
})
</script>

<template>
  <RouterLink class="back" to="/">← 返回工作台</RouterLink>
  <section v-if="video" class="detail-head">
    <div>
      <p class="eyebrow">VIDEO #{{ video.id }}</p>
      <h1>{{ video.videoTitle || video.fileName }}</h1>
      <p class="muted">{{ formatBytes(video.fileSize) }} · {{ video.fileMd5 }}</p>
    </div>
    <button v-if="!run" class="primary" :disabled="starting" @click="startAnalysis(false)">
      {{ starting ? '提交中…' : '创建 V2 分析' }}
    </button>
    <button v-else-if="run.status === 'FAILED'" class="primary" @click="retry">从 Checkpoint 恢复</button>
    <button v-if="run && finished" type="button" :disabled="starting" @click="startAnalysis(true)">强制重跑</button>
    <button v-if="run" type="button" @click="refreshNow">手动刷新</button>
  </section>

  <p v-if="notice" class="notice">{{ notice }}</p>

  <section class="metrics">
    <article><span>解析状态</span><strong>{{ run?.parseStatus || video?.status || '—' }}</strong></article>
    <article><span>Agent 阶段</span><strong>{{ phaseLabel }}</strong></article>
    <article><span>整体进度</span><strong>{{ run?.progress ?? video?.progress ?? 0 }}%</strong></article>
    <article><span>质量</span><strong :class="{ warn: run?.qualityStatus === 'DEGRADED' }">{{ run?.qualityStatus || 'PENDING' }}</strong></article>
  </section>

  <section v-if="run" class="panel run-panel">
    <div class="section-heading"><h2>Agent 运行</h2><span :class="['badge', run.status.toLowerCase()]">{{ run.status }}</span></div>
    <div class="progress"><span :style="{ width: `${run.progress}%` }" /></div>
    <div class="run-stats">
      <span>模型调用 {{ run.modelCallCount }}</span><span>Checkpoint 复用 {{ run.reusedCallCount }}</span>
      <span>重规划 {{ run.replanCount }} / {{ run.maxReplans }}</span>
    </div>
    <p v-if="run.errorMsg" class="error">{{ run.errorMsg }}</p>
  </section>

  <section class="two-column">
    <div class="panel">
      <div class="section-heading"><h2>ASR / OCR 对齐时间轴</h2><span>{{ context.length }} 个窗口</span></div>
      <div class="timeline">
        <article v-for="segment in context" :key="segment.segmentIndex">
          <time>{{ formatTime(segment.startMs) }} — {{ formatTime(segment.endMs) }}</time>
          <p><b>ASR</b>{{ segment.transcript || '此窗口无语音' }}</p>
          <p><b>OCR</b>{{ segment.ocrText || '此窗口无画面文字' }}</p>
          <small>{{ segment.evidenceIds.join(' · ') }}</small>
        </article>
        <p v-if="!context.length" class="empty">VideoContext 构建后将在这里显示。</p>
      </div>
    </div>

    <div class="panel artifact">
      <div class="section-heading"><h2>结构化产物</h2><span>{{ artifact?.schemaVersion || '等待生成' }}</span></div>
      <template v-if="artifact">
        <h3>概览</h3><p>{{ artifact.overview }}</p>
        <h3>关键点</h3>
        <ul><li v-for="item in artifact.keyPoints" :key="item.text">{{ item.text }} <small>{{ item.evidenceIds.join(', ') }}</small></li></ul>
        <h3>章节</h3>
        <article v-for="chapter in artifact.chapters" :key="`${chapter.startMs}-${chapter.title}`" class="chapter">
          <time>{{ formatTime(chapter.startMs) }}</time><div><b>{{ chapter.title }}</b><p>{{ chapter.summary }}</p></div>
        </article>
        <h3>质量</h3><p>{{ artifact.quality.status }} · 重规划 {{ artifact.quality.replanRounds }} 轮</p>
        <ul v-if="artifact.quality.issues.length"><li v-for="issue in artifact.quality.issues" :key="issue">{{ issue }}</li></ul>
      </template>
      <p v-else class="empty">Agent 成功发布后显示 VideoBriefArtifactV1。</p>
    </div>
  </section>
</template>
