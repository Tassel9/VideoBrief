<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api, errorMessage } from '../api'
import type { Video } from '../types'
import { DEFAULT_CHUNK_SIZE, formatBytes, md5Blob, md5File } from '../utils'

const videos = ref<Video[]>([])
const selected = ref<File>()
const uploadProgress = ref(0)
const uploadStage = ref('')
const notice = ref('')
const loading = ref(false)
const router = useRouter()

async function loadVideos() {
  try {
    videos.value = await api.videos()
  } catch (cause) {
    notice.value = errorMessage(cause)
  }
}

function choose(event: Event) {
  selected.value = (event.target as HTMLInputElement).files?.[0]
  uploadProgress.value = 0
  notice.value = ''
}

async function upload() {
  const file = selected.value
  if (!file) return
  loading.value = true
  notice.value = ''
  try {
    uploadStage.value = '计算文件 MD5'
    const fileMd5 = await md5File(file, DEFAULT_CHUNK_SIZE, (value) => (uploadProgress.value = value * 0.15))
    const init = await api.initUpload({
      fileMd5,
      fileName: file.name,
      fileSize: file.size,
      chunkSize: DEFAULT_CHUNK_SIZE,
      contentType: file.type || 'video/mp4',
      videoTitle: file.name.replace(/\.[^.]+$/, ''),
      autoAnalyze: true
    })

    if (init.instantUpload && init.userVideoId) {
      notice.value = '秒传成功：服务端已复用相同内容。'
      await loadVideos()
      await router.push(`/videos/${init.userVideoId}`)
      return
    }

    if (!init.uploadId) throw new Error('服务端未返回 uploadId')
    uploadStage.value = init.resumed ? '恢复未完成上传' : '上传分片'
    const completed = new Set(init.uploadedChunks ?? [])
    for (let index = 0; index < init.totalChunks; index += 1) {
      if (!completed.has(index)) {
        const chunk = file.slice(index * init.chunkSize, Math.min(file.size, (index + 1) * init.chunkSize))
        await api.uploadChunk(init.uploadId, index, await md5Blob(chunk), chunk)
      }
      uploadProgress.value = 15 + Math.round(((index + 1) / init.totalChunks) * 80)
    }

    uploadStage.value = '合并并校验完整文件'
    const result = await api.completeUpload(init.uploadId)
    uploadProgress.value = 100
    notice.value = init.resumed ? '断点续传完成。' : '上传完成，已触发解析。'
    await loadVideos()
    await router.push(`/videos/${result.userVideoId}`)
  } catch (cause) {
    notice.value = errorMessage(cause)
  } finally {
    loading.value = false
  }
}

onMounted(loadVideos)
</script>

<template>
  <section class="hero">
    <div>
      <p class="eyebrow">VIDEO CONTEXT · AGENT WORKFLOW</p>
      <h1>长视频，从素材到可验证结论</h1>
      <p class="muted">分片上传与内容去重，多模态时间轴融合，Checkpoint 驱动的多 Agent 分析。</p>
    </div>
    <div class="status-chip"><i /> Mock 模式默认可复现</div>
  </section>

  <section class="panel upload-panel">
    <div>
      <h2>上传视频</h2>
      <p class="muted">支持秒传、断点续传与 5 MB 分片校验。</p>
    </div>
    <label class="file-picker">
      <input type="file" accept="video/*" @change="choose" />
      <span>{{ selected ? `${selected.name} · ${formatBytes(selected.size)}` : '选择视频文件' }}</span>
    </label>
    <button class="primary" :disabled="!selected || loading" type="button" @click="upload">
      {{ loading ? uploadStage : '上传并分析' }}
    </button>
    <div v-if="loading || uploadProgress" class="progress"><span :style="{ width: `${uploadProgress}%` }" /></div>
    <p v-if="notice" class="notice">{{ notice }}</p>
  </section>

  <section class="section-heading"><h2>我的视频</h2><button class="ghost" @click="loadVideos">刷新</button></section>
  <section class="video-grid">
    <RouterLink v-for="video in videos" :key="video.id" class="video-card" :to="`/videos/${video.id}`">
      <div class="video-mark">▶</div>
      <div>
        <h3>{{ video.videoTitle || video.fileName }}</h3>
        <p>{{ formatBytes(video.fileSize) }} · {{ video.status || 'WAITING' }}</p>
        <div class="mini-progress"><span :style="{ width: `${video.progress ?? 0}%` }" /></div>
      </div>
    </RouterLink>
    <p v-if="!videos.length" class="empty">还没有视频，先上传一个小样本验证链路。</p>
  </section>
</template>
