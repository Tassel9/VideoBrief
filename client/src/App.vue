<template>
  <div class="app-stage">
    <header class="mast">
      <div class="wrap bar">
        <a class="wordmark" href="./" aria-label="VideoBrief 首页"><img src="./mark.svg" alt="" />VideoBrief</a>
        <span class="separator"></span>
        <button v-if="sidebar.visible" class="back" @click="returnHome"><ArrowLeft /> 返回视频库</button>
        <span v-else class="bar-label">视频工作台</span>
        <div class="bar-right">
          <span v-if="isOffline || uploading || activeTasks.length" class="system" role="status">{{ systemStatusText }}</span>
          <button class="guide-link" type="button" aria-label="使用指南" @click="guide.showModal()"><CircleHelp /> <span>使用指南</span></button>
          <a v-if="demo" class="btn solid" :href="'?demo=' + nextDemo.id" :title="nextDemo.title">下个示例 <ArrowRight /></a>
          <button v-else-if="!currentUser" class="btn solid" @click="openAuthModal">登录 / 注册</button>
          <div v-else class="profile">
            <span>{{ currentUser.nickname || currentUser.username }}</span>
            <button class="icon-btn" title="退出登录" aria-label="退出登录" @click="logout"><LogOut /></button>
          </div>
        </div>
      </div>
    </header>

    <main v-if="!sidebar.visible" class="wrap library">
      <input type="file" id="file-input" ref="filePicker" @change="handleFileChange" accept="video/*,.mkv,.m4v,.avi" hidden />
      <section class="hero" :class="{ dragging: isDragOver }" @dragenter.prevent="handleDragEnter"
        @dragover.prevent="isDragOver = true" @dragleave.prevent="handleDragLeave" @drop.prevent="handleDrop">
        <div class="hero-copy">
          <div class="eyebrow"><AudioLines /> VIDEO INTELLIGENCE</div>
          <template v-if="!uploading">
            <h1>{{ isDragOver ? '松开以上传视频' : '从长视频提炼关键结论' }}</h1>
            <p>点击时间戳回看原片，核对证据，继续追问。</p>
            <div class="upload-actions">
              <button class="btn accent" @click="chooseFile"><Upload />上传视频</button>
              <span>或将文件拖到这里</span>
            </div>
          </template>
          <div v-else class="progress-box">
            <h2>{{ uploadProgress.label }} {{ uploadProgress.percent }}%</h2>
            <p>{{ uploadProgress.filename }}</p>
            <progress :value="uploadProgress.percent" max="100" aria-label="视频上传进度"></progress>
            <div class="row"><span>{{ uploadProgress.detail }}</span><button @click="cancelUpload">取消上传</button></div>
            <p v-if="uploadProgress.warning" role="status">{{ uploadProgress.warning }}</p>
          </div>
        </div>
      </section>
      <div v-if="resumableFile && !uploading" class="resume" role="status">
        <span>{{ resumeHint }}</span>
        <button class="btn" @click="discardResumableUpload">重新开始</button>
        <button class="btn solid" @click="resumeUpload">继续上传</button>
      </div>
      <section class="shelf">
        <div class="shelf-head">
          <div v-if="currentUser" class="library-tabs">
            <button :class="{ active: !examples }" @click="examples = false">我的视频</button>
            <button :class="{ active: examples }" @click="examples = true">示例视频</button>
          </div>
          <h2 v-else>示例视频</h2>
          <div class="tools">
            <label class="search">
              <Search /><input type="search" v-model="searchQuery" aria-label="搜索视频" placeholder="搜索视频" />
            </label>
            <div class="view-toggle">
              <button type="button" title="网格视图" aria-label="网格视图" :aria-pressed="!compact" @click="compact = false"><LayoutGrid /></button>
              <button type="button" title="列表视图" aria-label="列表视图" :aria-pressed="compact" @click="compact = true"><List /></button>
            </div>
          </div>
        </div>
        <div v-if="visibleList.length" class="catalog" :class="{ compact }">
          <article v-for="item in visibleList" :key="item.id" class="video-card">
            <button class="video-link" :disabled="!showSamples && item.status !== 'COMPLETED'"
              :title="showSamples ? '打开示例报告' : actionTitle(item, '分析视频')" @click="viewItem(item)">
              <div class="thumbnail">
                <ChapterCover v-if="showSamples" :media-id="item.id" />
                <img v-else-if="item.coverUrl && !unavailableCovers.has(item.id)" :src="item.coverUrl" alt="" @error="unavailableCovers.add(item.id)" />
                <div v-else class="file-cover"><Clapperboard /></div>
                <span class="duration" v-if="item.duration">{{ item.duration }}</span>
              </div>
              <div class="video-info">
                <div>
                  <h3 :title="item.title || item.filename">{{ item.title || item.filename }}</h3>
                  <p v-if="showSamples">{{ item.category }} <span>·</span> {{ item.hits.length }} 处时间戳证据</p>
                  <p v-else :title="cardStatusTitle(item)"><span :class="cardStatusClass(item)">{{ cardStatusLabel(item) }}</span> · {{ formatTime(item.uploadTime) }}</p>
                </div>
                <ArrowUpRight />
              </div>
            </button>
            <div v-if="!showSamples" class="file-actions">
              <button :disabled="item.status !== 'COMPLETED'" @click="downloadAudio(item)"><AudioLines /> 下载音频</button>
              <button :disabled="item.status !== 'COMPLETED'" @click="transcribe(item.id)"><FileText /> 提取文字</button>
              <button :disabled="deletingId === item.id" :aria-label="'删除 ' + item.filename" title="删除视频" @click="deleteItem(item)"><Trash2 /></button>
            </div>
          </article>
        </div>
        <div v-else class="empty">
          <Clapperboard />
          <h3>{{ searchQuery ? '没有匹配的视频' : '上传第一个视频，开始分析' }}</h3>
          <button v-if="searchQuery" class="btn" @click="searchQuery = ''">清空搜索</button>
          <button v-else class="btn" @click="examples = true">浏览示例</button>
        </div>
      </section>
    </main>

    <main v-else ref="sidebarPanel" class="wrap studio" tabindex="-1">
      <div class="document-head">
        <div class="document-title">
          <span v-if="demo" class="sample-tag">示例</span>
          <h1>{{ currentTitle }}</h1>
        </div>
        <div v-if="!sidebar.loading && (sidebar.type === 'text' || sidebar.mode === 'result')" class="doc-actions">
          <button v-if="sidebar.type === 'ai'" class="btn" :disabled="sidebar.followUpLoading || sidebar.rerunLoading" @click="startNewAnalysis"><SlidersHorizontal /> 调整目标</button>
          <button class="btn" :disabled="!sidebar.content" @click="copyResult"><Copy /> 复制</button>
          <button class="btn solid" :disabled="!sidebar.content" @click="downloadResult"><Download /> 导出 {{ sidebar.type === 'ai' ? 'Markdown' : '文本' }}</button>
        </div>
      </div>

      <div class="desks" :class="{ transcript: sidebar.type === 'text' }">
        <EvidencePanel v-if="sidebar.type === 'ai'" ref="sourcePanel" :state="sidebar" :demo="demo"
          @search="searchEvidence" @error="handlePlaybackError" @retry="retryPlayback" @message="showMsg" />
        <section ref="sidebarBody" class="paper">
          <div v-if="sidebar.loading" class="loading">
            <LoaderCircle class="spin" />
            <h2 aria-live="polite">{{ loadingHeadline }}</h2>
            <p v-if="sidebar.streamOffline" role="status">正在重连（第 {{ sidebar.streamRetry }} 次），服务端任务仍在进行</p>
            <p>可返回视频库，任务完成后会收到提示。</p>
            <ol v-if="sidebar.plan?.tasks?.length"><li v-for="task in sidebar.plan.tasks" :key="task">{{ task }}</li></ol>
            <div class="stage-list"><span v-for="stage in traceStages" :key="stage[0]">{{ stage[0] }} · {{ stage[1] }}</span></div>
          </div>
          <div v-else-if="sidebar.type === 'text'" class="text-content">
            <h2>语音转写 <small>{{ transcriptMeta }}</small></h2>
            <p v-if="sidebar.error" class="error" role="alert">{{ sidebar.error }}</p>
            <pre>{{ sidebar.content || '当前没有可展示的转写文本。' }}</pre>
          </div>
          <form v-else-if="sidebar.mode === 'compose'" class="composer" @submit.prevent="submitAgent">
            <h2>设置分析目标</h2>
            <p v-if="demo" class="hint">演示模式会展示预置的示例报告。</p>
            <p v-if="sidebar.error" class="error" role="alert">{{ sidebar.error }}</p>
            <h3>分析模式</h3>
            <div class="options">
              <button type="button" v-for="m in analysisModes" :key="m.value" :aria-pressed="sidebar.analysisMode === m.value"
                @click="sidebar.analysisMode = m.value">{{ m.title }}</button>
            </div>
            <p class="hint">{{ analysisModes.find(m => m.value === sidebar.analysisMode)?.description }}</p>
            <h3><label for="goal">希望从视频中了解什么？</label></h3>
            <textarea id="goal" v-model="sidebar.goal" maxlength="500" rows="5" required
              @keydown.ctrl.enter.prevent="submitAgent" @keydown.meta.enter.prevent="submitAgent"></textarea>
            <div class="presets">
              <button type="button" v-for="p in goalPresets" :key="p.title" :title="p.description" @click="sidebar.goal = p.prompt">{{ p.title }}</button>
              <small>{{ sidebar.goal.length }}/500</small>
            </div>
            <div class="submit-row">
              <button type="button" v-if="sidebar.content" class="btn" @click="restoreReport">返回报告</button>
              <button class="btn accent" :disabled="!sidebar.goal.trim()"><Sparkles /> 开始分析</button>
            </div>
          </form>
          <template v-else>
            <div class="paper-tabs">
              <button :aria-pressed="!inspecting" @click="inspecting = false"><NotepadText /> 分析报告</button>
              <button v-if="sidebar.plan?.tasks?.length || traceStages.length" :aria-pressed="inspecting" @click="inspecting = true"><Activity /> 执行详情</button>
              <span v-if="sidebar.evaluation?.criticPassed" class="verified"><CircleCheck /> 校验通过</span>
              <span v-else-if="sidebar.evaluation?.criticPassed === false" class="review">待复核</span>
            </div>
            <div v-if="!inspecting" class="reading">
              <div class="markdown-content" v-html="renderedMarkdown" @click="seekEvidence"></div>
              <div class="feedback">
                这份报告有帮助吗？
                <button :disabled="sidebar.feedbackLoading" :aria-pressed="sidebar.feedback === 1" @click="sendFeedback(1)" aria-label="有帮助"><ThumbsUp /></button>
                <button :disabled="sidebar.feedbackLoading" :aria-pressed="sidebar.feedback === -1" @click="sendFeedback(-1)" aria-label="需改进"><ThumbsDown /></button>
              </div>
            </div>
            <div v-else class="agent-inspector-content">
              <p v-if="demo" class="hint">本页展示示例计划、耗时与校验记录。</p>
              <div v-if="sidebar.plan?.tasks?.length" class="agent-meta-block">
                <span class="meta-label">Planner 任务</span>
                <div v-if="sidebar.editingPlan" class="plan-editor">
                  <div v-for="(_, index) in sidebar.planDraft" :key="index" class="plan-editor-row">
                    <input v-model="sidebar.planDraft[index]" maxlength="500" :aria-label="`任务 ${index + 1}`" />
                    <button type="button" title="删除任务" @click="removePlanTask(index)">×</button>
                  </div>
                  <button v-if="sidebar.planDraft.length < 5" type="button" @click="addPlanTask">添加任务</button>
                  <div class="plan-editor-actions">
                    <button type="button" @click="cancelPlanEdit">取消</button>
                    <button type="button" :disabled="sidebar.rerunLoading" @click="rerunWithPlan">
                      {{ sidebar.rerunLoading ? '提交中' : '按新计划重跑' }}
                    </button>
                  </div>
                </div>
                <template v-else>
                  <ol><li v-for="task in sidebar.plan.tasks" :key="task">{{ task }}</li></ol>
                  <button type="button" class="plan-edit-trigger" @click="startPlanEdit">调整计划</button>
                </template>
              </div>
              <div v-if="traceStages.length" class="agent-meta-block">
                <span class="meta-label">执行轨迹</span>
                <div class="stage-list"><span v-for="stage in traceStages" :key="stage[0]">{{ stage[0] }} · {{ stage[1] }}</span></div>
              </div>
              <div v-if="sidebar.evaluation && Object.keys(sidebar.evaluation).length" class="quality-row">
                <span>结构完整 {{ sidebar.evaluation.structuredValid ? '通过' : '待完善' }}</span>
                <span>证据支持 {{ formatPercent(sidebar.evaluation.evidenceSupportRate) }}</span>
                <span>Critic {{ sidebar.evaluation.criticPassed ? '通过' : '达到轮次上限' }}</span>
              </div>
            </div>

            <form v-if="!inspecting" class="ask" @submit.prevent="submitFollowUp">
              <textarea v-model="sidebar.followUp" maxlength="500" rows="1" aria-label="继续追问"
                :placeholder="demo ? demo.prompt : '基于这段视频继续追问…'"
                @keydown.ctrl.enter.prevent="submitFollowUp" @keydown.meta.enter.prevent="submitFollowUp"></textarea>
              <button aria-label="发送追问" title="发送追问 (Ctrl / ⌘ + Enter)" :disabled="sidebar.followUpLoading || !sidebar.followUp.trim()">
                <LoaderCircle v-if="sidebar.followUpLoading" class="spin" /><ArrowUp v-else />
              </button>
            </form>
          </template>
        </section>
      </div>
    </main>

    <dialog class="guide" ref="guide">
      <div class="row"><h2>使用指南</h2><button class="icon-btn" aria-label="关闭指南" @click="guide.close()"><X /></button></div>
      <h3>01　上传视频</h3><p>登录后选择或拖入本地视频。分片上传中断后，可在同一浏览器重新选择原文件，继续上传。默认解析时长上限为 10 分钟。</p>
      <h3>02　设定目标</h3><p>选择模式并描述你想了解的问题。分析期间可以返回视频库，再从视频卡片查看任务进度。</p>
      <h3>03　核对结论</h3><p>点击时间戳跳转原片，或搜索画面文字和语音。你可以继续追问、调整计划或导出 Markdown。</p>
      <p class="hint">示例使用本地课件和预设内容，点击时间戳可切换课件。示例中的追问按关键词查找片段。</p>
    </dialog>
    <div v-if="showAuthModal" class="auth-backdrop" @click.self="closeAuthModal">
      <div
          ref="authPanel"
          class="auth-panel"
          role="dialog"
          aria-modal="true"
          aria-labelledby="auth-title"
          @keydown="trapAuthFocus"
      >
        <div class="auth-header">
          <h2 id="auth-title" class="auth-title">{{ authMode === 'login' ? '用户登录' : '新用户注册' }}</h2>
          <button class="icon-btn" @click="closeAuthModal" aria-label="关闭登录窗口">×</button>
        </div>
        <form class="auth-body" @submit.prevent="handleAuth">
          <div class="input-group">
            <label for="auth-username">用户名</label>
            <input id="auth-username" v-model="authForm.username" type="text" placeholder="输入账号" autocomplete="username" />
          </div>
          <div class="input-group">
            <label for="auth-password">密码</label>
            <input id="auth-password" v-model="authForm.password" type="password" placeholder="输入密码" :autocomplete="authMode === 'login' ? 'current-password' : 'new-password'" />
          </div>
          <div class="input-group" v-if="authMode === 'register'">
            <label for="auth-nickname">昵称</label>
            <input id="auth-nickname" v-model="authForm.nickname" type="text" placeholder="设置一个好听的名字" autocomplete="nickname" />
          </div>
          <div class="auth-action">
            <button type="submit" class="btn accent" :disabled="authLoading">
              <span v-if="!authLoading">{{ authMode === 'login' ? '立即登录' : '提交注册' }}</span>
              <span v-else>请求处理中...</span>
            </button>
          </div>
          <div class="auth-toggle">
            <span class="toggle-text">{{ authMode === 'login' ? '没有账号?' : '已有账号?' }}</span>
            <button type="button" class="toggle-link" @click="switchAuthMode()">{{ authMode === 'login' ? '去注册' : '去登录' }}</button>
          </div>
          <p
              v-if="authMessage"
              class="auth-msg"
              :class="{'error': authError}"
              :role="authError ? 'alert' : 'status'"
              aria-live="polite"
          >{{ authMessage }}</p>
        </form>
      </div>
    </div>

    <div v-if="message" class="toast" :class="{ error: messageIsError }" :role="messageIsError ? 'alert' : 'status'">
      {{ message }}<button v-if="messageIsError" aria-label="关闭提示" @click="dismissMessage"><X /></button>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, watch, onMounted, onUnmounted } from 'vue'
import { apiRequest, clearAuthToken, hasAuthToken, setAuthToken } from './api'
import {
  forgetUploadProgress,
  formatBytes,
  formatDurationText,
  hasUploadProgress,
  uploadVideoInChunks,
  validateVideoFile
} from './chunkUpload'
import { demos } from './demoData'
import ChapterCover from './ChapterCover.vue'
import EvidencePanel from './EvidencePanel.vue'
import {
  Activity, ArrowLeft, ArrowRight, ArrowUp, ArrowUpRight, AudioLines, CircleCheck, CircleHelp, Clapperboard, Copy,
  Download, FileText, LayoutGrid, List, LoaderCircle, LogOut, NotepadText, Search,
  SlidersHorizontal, Sparkles, ThumbsDown, ThumbsUp, Trash2, Upload, X
} from '@lucide/vue'
import { createTaskStreams } from './taskEvents'
import { useAnalysisWorkspace } from './useAnalysisWorkspace'

// --- 变量定义 ---
const demoId = new URLSearchParams(window.location.search).get('demo')
const demo = demoId === null ? undefined : demos.find(item => item.id === Number(demoId)) || demos[0]
const nextDemo = demos[(demos.indexOf(demo) + 1) % demos.length]
const guide = ref(null)
const filePicker = ref(null)
const compact = ref(false)
const examples = ref(false)
const unavailableCovers = ref(new Set())
const inspecting = ref(false)
const showSamples = computed(() => !currentUser.value || examples.value)
const currentTitle = computed(() => demo?.title || list.value.find(item => item.id === sidebar.value.mediaId)?.filename || sidebar.value.title)
const chooseFile = () => currentUser.value ? filePicker.value?.click() : openAuthModal()
const viewItem = item => {
  if (showSamples.value && (uploading.value || activeTasks.value.length)) {
    window.open('?demo=' + item.id, '_blank', 'noopener')
    return
  }
  if (showSamples.value) window.location.assign('?demo=' + item.id)
  else openAgent(item)
}
const returnHome = () => {
  if (demo) window.location.assign('./')
  else closeSidebar()
}
const MESSAGE_TIMEOUT_MS = 4000
const file = ref(null)
const message = ref('')
const messageIsError = ref(false)
const uploading = ref(false)
const uploadProgress = ref({ label: '准备上传', filename: '', percent: null, detail: '', warning: '' })
const uploadAbort = ref(null)
const resumableFile = ref(null)
const resumableChunks = ref({ done: 0, total: 0 })
const list = ref([])
const searchQuery = ref('')
const sourcePanel = ref(null)
const sidebarPanel = ref(null)
const sidebarBody = ref(null)
const authPanel = ref(null)
const deletingId = ref(null)
const isOffline = ref(typeof navigator !== 'undefined' && navigator.onLine === false)
const activeTasks = ref([])
const elapsedSeconds = ref(0)
const visibleList = computed(() => {
  const query = searchQuery.value.trim().toLocaleLowerCase()
  const items = showSamples.value ? demos : list.value
  if (!query) return items
  return items.filter(item => [item.filename, item.category].some(field => field?.toLocaleLowerCase().includes(query)))
})
const isDragOver = ref(false)
const currentUser = ref(null)
const showAuthModal = ref(false)
const authMode = ref('login')
const authLoading = ref(false)
const authMessage = ref('')
const authError = ref(false)
const authForm = ref({ username: '', password: '', nickname: '' })
const taskStreams = createTaskStreams({
  onActiveChange: tasks => { activeTasks.value = tasks }
})
const VIDEO_EXTENSIONS = new Set(['mp4', 'mov', 'mkv', 'avi', 'webm', 'm4v'])
let dragDepth = 0
let messageTimer = null
let elapsedTimer = null
let lastUploadProgress = {}
let focusBeforeAuth = null
let focusBeforeSidebar = null

// --- 状态展示 ---
const activeTaskOf = mediaId => activeTasks.value.find(task => String(task.id) === String(mediaId))

const systemStatusText = computed(() => {
  if (isOffline.value) return '网络已断开'
  if (uploading.value) {
    return uploadProgress.value.percent !== null
      ? `上传 ${uploadProgress.value.percent}%`
      : '处理中'
  }
  if (activeTasks.value.length) return `后台任务 ${activeTasks.value.length}`
  return '系统就绪'
})

const cardStatusClass = item => {
  if (activeTaskOf(item.id)) return 'processing'
  return mediaStatusClass(item.status)
}
const cardStatusLabel = item => {
  const task = activeTaskOf(item.id)
  if (task) return task.type === 'ai' ? '分析中' : '转写中'
  return mediaStatusLabel(item.status)
}
const cardStatusTitle = item => {
  const task = activeTaskOf(item.id)
  if (!task) return null
  return task.type === 'ai'
    ? 'AI 分析正在后台执行，完成后会提示你'
    : '文字提取正在后台执行，完成后会提示你'
}
const actionTitle = (item, label) => item.status === 'COMPLETED'
  ? null
  : `视频尚未处理完成，暂时无法${label}`

const elapsedLabel = computed(() => {
  const total = elapsedSeconds.value
  if (total < 1) return ''
  const minutes = String(Math.floor(total / 60)).padStart(2, '0')
  return `${minutes}:${String(total % 60).padStart(2, '0')}`
})

const loadingHeadline = computed(() => {
  const fallback = sidebar.value.type === 'ai'
    ? 'Agent 正在分析视频证据'
    : '正在识别视频语音'
  const headline = sidebar.value.statusMessage || fallback
  // 用“已等待”而不是“已运行”：接管历史任务时计时是从打开面板算起的。
  return elapsedLabel.value ? `${headline} · 已等待 ${elapsedLabel.value}` : headline
})

const transcriptMeta = computed(() => {
  const length = sidebar.value.content?.length || 0
  if (!length) return ''
  return `共 ${length.toLocaleString('zh-CN')} 字`
})

const resumeHint = computed(() => {
  const target = resumableFile.value
  if (!target) return ''
  const { done, total } = resumableChunks.value
  const progress = total ? `已完成 ${Math.round((done / total) * 100)}%` : '已保留上传进度'
  return `${target.name} ${progress}，可继续未完成的上传`
})

// --- 核心业务逻辑 ---

const handleDragEnter = () => {
  dragDepth += 1
  isDragOver.value = true
}

// 拖过子元素也会触发 dragleave，用进出计数避免提示文案反复闪烁。
const handleDragLeave = () => {
  dragDepth = Math.max(0, dragDepth - 1)
  if (!dragDepth) isDragOver.value = false
}

const resetDragState = () => {
  dragDepth = 0
  isDragOver.value = false
}

/** 统一入口：登录、格式、体积三道校验全部在进入上传态之前完成。 */
const startUpload = async (selectedFile, extraFileCount = 0) => {
  if (uploading.value) {
    showMsg('已有上传任务在进行，请等当前任务结束', true)
    return
  }
  if (!currentUser.value) {
    showMsg('权限受限：请先登录系统', true)
    openAuthModal()
    return
  }
  if (!selectedFile) return
  if (!isSupportedVideo(selectedFile)) {
    showMsg(`${selectedFile.name} 不是受支持的视频格式`, true)
    return
  }
  const invalid = validateVideoFile(selectedFile)
  if (invalid) {
    showMsg(`${invalid}`, true)
    return
  }
  if (extraFileCount > 0) {
    showMsg(`一次只处理一个视频，已选择 ${selectedFile.name}，其余 ${extraFileCount} 个已忽略`)
  }
  file.value = selectedFile
  await uploadFile()
}

const handleFileChange = async (e) => {
  const selected = e.target.files
  await startUpload(selected?.[0], Math.max(0, (selected?.length || 0) - 1))
  e.target.value = ''
}

const handleDrop = async (e) => {
  resetDragState()
  const dropped = e.dataTransfer?.files
  if (!dropped?.length) return
  await startUpload(dropped[0], dropped.length - 1)
}

const buildUploadWarning = progress => {
  if (progress.retryingCount) {
    return `网络不稳定，正在重试 ${progress.retryingCount} 个分片（第 ${progress.retryAttempt}/${progress.retryMaxAttempts} 次）`
  }
  if (progress.resumedChunks) {
    return `已续传：跳过 ${progress.resumedChunks} 个此前完成的分片`
  }
  return ''
}

const applyUploadProgress = progress => {
  lastUploadProgress = progress
  const merging = progress.phase === 'merging'
  const detail = [`${formatBytes(progress.uploadedBytes)} / ${formatBytes(progress.totalBytes)}`]
  detail.push(`分片 ${progress.completedChunks}/${progress.totalChunks}`)
  if (!merging && progress.bytesPerSecond) {
    detail.push(`${formatBytes(progress.bytesPerSecond)}/s`)
    const eta = formatDurationText(progress.etaSeconds)
    if (eta) detail.push(`剩余约 ${eta}`)
  }
  uploadProgress.value = {
    label: merging ? '分片已全部送达，正在服务端合并' : '正在安全上传',
    filename: file.value?.name || uploadProgress.value.filename,
    percent: progress.percent,
    detail: detail.join(' · '),
    warning: buildUploadWarning(progress)
  }
}

const rememberResumableUpload = target => {
  if (!target || !hasUploadProgress(target)) {
    resumableFile.value = null
    return
  }
  resumableFile.value = target
  resumableChunks.value = {
    done: lastUploadProgress.completedChunks || 0,
    total: lastUploadProgress.totalChunks || 0
  }
}

const uploadFile = async () => {
  const target = file.value
  if (!target) return

  const controller = new AbortController()
  uploadAbort.value = controller
  uploading.value = true
  resumableFile.value = null
  lastUploadProgress = {}
  const uploadUserId = currentUser.value?.id
  uploadProgress.value = {
    label: hasUploadProgress(target) ? '正在核对已上传分片' : '准备分片上传',
    filename: target.name,
    percent: 0,
    detail: `0 B / ${formatBytes(target.size)}`,
    warning: ''
  }

  try {
    const uploadedMedia = await uploadVideoInChunks(target, applyUploadProgress, controller.signal)
    if (currentUser.value?.id !== uploadUserId) return
    resumableFile.value = null
    examples.value = false
    searchQuery.value = ''
    showMsg(`${target.name} 上传完成`)
    await fetchList({ notify: true })
    if (!sidebar.value.visible && currentUser.value?.id === uploadUserId) openAgent(uploadedMedia)
  } catch (error) {
    if (currentUser.value?.id !== uploadUserId) return
    rememberResumableUpload(target)
    if (error?.aborted) {
      showMsg('上传已取消，进度已保留，可点“继续上传”接着传')
      return
    }
    console.error(error)
    showMsg(
      resumableFile.value
        ? `上传中断：${error.message}（进度已保留，可继续上传）`
        : `上传失败：${error.message}`,
      true
    )
  } finally {
    uploading.value = false
    uploadAbort.value = null
    file.value = null
  }
}

const cancelUpload = () => {
  if (!uploadAbort.value) return
  uploadProgress.value = { ...uploadProgress.value, label: '正在取消上传', warning: '' }
  uploadAbort.value.abort()
}

const resumeUpload = async () => {
  const target = resumableFile.value
  if (!target || uploading.value) return
  file.value = target
  await uploadFile()
}

const discardResumableUpload = () => {
  forgetUploadProgress(resumableFile.value)
  resumableFile.value = null
  resumableChunks.value = { done: 0, total: 0 }
  showMsg('已清除保留的上传进度，下次将从头开始')
}

/** 成功提示自动消失；错误提示保留到用户点掉，避免关键失败原因 4 秒后就没了。 */
const showMsg = (msg, isError = false) => {
  clearTimeout(messageTimer)
  messageTimer = null
  message.value = msg
  messageIsError.value = isError
  if (isError) return
  messageTimer = setTimeout(() => {
    if (message.value !== msg) return
    message.value = ''
    messageIsError.value = false
  }, MESSAGE_TIMEOUT_MS)
}

const dismissMessage = () => {
  if (!messageIsError.value) return
  clearTimeout(messageTimer)
  messageTimer = null
  message.value = ''
  messageIsError.value = false
}

const fetchList = async ({ notify = false } = {}) => {
  if (demo) return list.value
  if (!currentUser.value) {
    list.value = []
    return list.value
  }
  try {
    // 带时间戳绕开浏览器缓存，避免删除/新增之后列表还是旧的。
    const res = await apiRequest(`/media/list?_t=${Date.now()}`)
    if (res.status === 401) return null
    if (!res.ok) throw new Error('加载视频列表失败')
    list.value = await res.json()
  } catch (error) {
    console.error(error)
    if (notify) showMsg('视频资料库加载失败，请稍后刷新', true)
    return null
  }
  return list.value
}

const isSupportedVideo = selectedFile => {
  if (selectedFile.type?.startsWith('video/')) return true
  const extension = selectedFile.name?.split('.').pop()?.toLowerCase()
  return VIDEO_EXTENSIONS.has(extension)
}

const mediaStatusClass = status => ['COMPLETED', 'PROCESSING', 'FAILED'].includes(status)
  ? status.toLowerCase()
  : 'unknown'
const mediaStatusLabel = status => ({
  COMPLETED: '可分析',
  PROCESSING: '处理中',
  FAILED: '失败'
})[status] || '等待中'

const {
  sidebar,
  goalPresets,
  analysisModes,
  traceStages,
  renderedMarkdown,
  transcribe,
  closeSidebar,
  openAgent,
  submitAgent,
  startNewAnalysis: composeAnalysis,
  showDemoResult,
  startPlanEdit,
  cancelPlanEdit,
  addPlanTask,
  removePlanTask,
  rerunWithPlan,
  submitFollowUp,
  searchEvidence,
  sendFeedback,
  retryPlayback,
  handlePlaybackError,
  resetWorkspace,
  discardMediaWorkspace,
  formatPercent
} = useAnalysisWorkspace({
  demo,
  taskStreams,
  showMessage: showMsg,
  refreshMediaList: fetchList,
  findMediaItem: id => list.value.find(item => item.id === id),
  onAnswerAppended: () => scrollToLatestAnswer()
})

/** 追问的答案追加在长文末尾，主动滚过去，否则用户会以为“点了没反应”。 */
const scrollToLatestAnswer = async () => {
  await nextTick()
  const container = sidebarBody.value?.querySelector('.markdown-content')
  if (!container) return
  const headings = container.querySelectorAll('h2, h3')
  const anchor = headings.length ? headings[headings.length - 1] : container.lastElementChild
  anchor?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

const seekEvidence = event => {
  const link = event.target.closest('a[href^="#video-t="]')
  if (!link) return
  event.preventDefault()
  sourcePanel.value?.seek(Number(link.getAttribute('href').split('=')[1]))
}

let savedGoal, savedMode
const restoreReport = () => {
  sidebar.value.goal = savedGoal
  sidebar.value.analysisMode = savedMode
  sidebar.value.mode = 'result'
}
const startNewAnalysis = () => {
  savedGoal = sidebar.value.goal
  savedMode = sidebar.value.analysisMode
  cancelPlanEdit()
  composeAnalysis()
}
watch(() => [sidebar.value.mode, sidebar.value.loading, sidebar.value.mediaId], () => {
  inspecting.value = false
})
watch(showSamples, () => { searchQuery.value = '' })

/** Clipboard API 在非 HTTPS 环境不可用，这里保留一条降级路径，避免“复制失败”变成死路。 */
const copyToClipboard = async text => {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    // 继续走下面的降级方案。
  }
  try {
    const scratch = document.createElement('textarea')
    scratch.value = text
    scratch.setAttribute('readonly', '')
    scratch.style.position = 'fixed'
    scratch.style.top = '0'
    scratch.style.opacity = '0'
    document.body.appendChild(scratch)
    scratch.select()
    const copied = document.execCommand('copy')
    document.body.removeChild(scratch)
    return copied
  } catch {
    return false
  }
}

const copyResult = async () => {
  const content = sidebar.value.content
  if (!content) {
    showMsg('还没有可复制的内容', true)
    return
  }
  const label = sidebar.value.type === 'ai' ? '分析结果' : '转写全文'
  if (await copyToClipboard(content)) showMsg(`${label}已复制`)
  else showMsg('复制失败，请手动选中内容后复制', true)
}

const resultFileBaseName = () => {
  const title = sidebar.value.title || ''
  const raw = title.split(' · ').slice(1).join(' · ') || title
  const cleaned = raw.replace(/\.[^/.]+$/, '').replace(/[\\/:*?"<>|]/g, '_').trim()
  return cleaned || (sidebar.value.type === 'ai' ? 'analysis' : 'transcript')
}

const downloadResult = () => {
  const content = sidebar.value.content
  if (!content) {
    showMsg('还没有可导出的内容', true)
    return
  }
  const isMarkdown = sidebar.value.type === 'ai'
  const blob = new Blob([content], {
    type: isMarkdown ? 'text/markdown;charset=utf-8' : 'text/plain;charset=utf-8'
  })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `${resultFileBaseName()}.${isMarkdown ? 'md' : 'txt'}`
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  // 立刻 revoke 在部分浏览器会导致下载拿不到内容，延后一拍更稳。
  setTimeout(() => URL.revokeObjectURL(url), 0)
  showMsg(`已导出 ${link.download}`)
}

const deleteItem = async (item) => {
  if (deletingId.value) return
  const runningTask = activeTaskOf(item.id)
  const warning = runningTask
    ? '\n\n注意：该视频还有任务正在后台执行，删除后这次的结果会丢失。'
    : ''
  if (!confirm(`确认要永久删除 "${item.filename}" 吗？${warning}`)) return
  deletingId.value = item.id
  try {
    const res = await apiRequest(`/media/delete?id=${item.id}`, { method: 'DELETE' })
    const text = await res.text()
    if (res.ok) {
      showMsg(`已删除 ${item.filename}`)
      list.value = list.value.filter(i => i.id !== item.id)
      discardMediaWorkspace(item.id)
    } else {
      showMsg('' + text, true)
    }
  } catch (e) {
    showMsg('删除请求失败', true)
  } finally {
    deletingId.value = null
  }
}

const formatTime = (timeStr) => {
  if (!timeStr) return '--'
  const date = new Date(timeStr)
  if (Number.isNaN(date.getTime())) return '--'
  return `${date.getMonth() + 1}/${date.getDate()} ${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

const downloadAudio = async (item) => {
  let fileName = item.filename || 'audio.mp3';
  fileName = fileName.replace(/\.[^/.]+$/, "") + ".mp3";
  try {
    showMsg('正在转码并下载...')
    const res = await apiRequest(`/analysis/download?id=${item.id}`)
    // 失败时后端返回的是 JSON 信封，api.js 会把 message 解包给 text()，
    // 这里读出来向上抛，避免把“视频不存在 / 无权访问 / 转码失败”统一显示成同一句话。
    if (!res.ok) throw new Error((await res.text()) || '请稍后重试')
    const blob = await res.blob()
    const downloadUrl = window.URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = downloadUrl
    link.download = fileName
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    window.URL.revokeObjectURL(downloadUrl)
    showMsg('下载完成')
  } catch (e) {
    showMsg('音频下载失败：' + (e?.message || '请稍后重试'), true)
  }
}

const restoreFocus = element => {
  if (element?.isConnected && typeof element.focus === 'function') element.focus()
}

const openAuthModal = () => {
  if (showAuthModal.value) return
  focusBeforeAuth = document.activeElement
  showAuthModal.value = true
  authMessage.value = ''
  authForm.value = { username: '', password: '', nickname: '' }
}
const closeAuthModal = () => {
  showAuthModal.value = false
  restoreFocus(focusBeforeAuth)
  focusBeforeAuth = null
}
const closeActiveOverlay = () => {
  if (guide.value?.open) return
  if (showAuthModal.value) closeAuthModal()
  else if (sidebar.value.visible) returnHome()
}
const handleKeydown = event => {
  if (event.key === 'Escape') closeActiveOverlay()
}

/** 弹窗内循环 Tab，键盘用户不会一路跳到被遮住的背景里。 */
const trapAuthFocus = event => {
  if (event.key !== 'Tab' || !authPanel.value) return
  const focusable = [...authPanel.value.querySelectorAll('button, input, [tabindex]:not([tabindex="-1"])')]
    .filter(element => !element.disabled && element.offsetParent !== null)
  if (!focusable.length) return
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  const active = document.activeElement
  if (event.shiftKey && (active === first || !authPanel.value.contains(active))) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && active === last) {
    event.preventDefault()
    first.focus()
  }
}

const switchAuthMode = ({ keepMessage = false } = {}) => {
  authMode.value = authMode.value === 'login' ? 'register' : 'login'
  if (!keepMessage) authMessage.value = ''
}
const handleAuth = async () => {
  if (!authForm.value.username || !authForm.value.password) {
    authMessage.value = '请输入完整的账号和密码'
    authError.value = true
    return
  }
  authLoading.value = true
  authMessage.value = ''
  const endpoint = authMode.value === 'login' ? '/user/login' : '/user/register'
  try {
    const res = await apiRequest(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(authForm.value)
    })
    if (!res.ok) {
      authMessage.value = (await res.text()) || `请求失败（HTTP ${res.status}）`
      authError.value = true
      return
    }
    const data = await res.json().catch(() => null)
    if (!data?.userInfo) {
      authMessage.value = '服务端返回异常，请稍后重试'
      authError.value = true
      return
    }
    if (authMode.value === 'login') {
      currentUser.value = data.userInfo
      localStorage.setItem('user', JSON.stringify(data.userInfo))
      setAuthToken(data.token)
      closeAuthModal()
      showMsg(`欢迎回来，${data.userInfo.nickname}`)
      fetchList({ notify: true })
    } else {
      authMessage.value = '注册成功，账号密码已保留，直接点“立即登录”即可'
      authError.value = false
      setTimeout(() => switchAuthMode({ keepMessage: true }), 900)
    }
  } catch (e) {
    console.error(e)
    authMessage.value = e?.message || '网络连接错误'
    authError.value = true
  } finally {
    authLoading.value = false
  }
}
/** 退出与登录失效走同一套清理，避免两处漏掉不同的字段。 */
const resetSessionState = () => {
  uploadAbort.value?.abort()
  uploadAbort.value = null
  taskStreams.stopAll()
  resetWorkspace()
  currentUser.value = null
  list.value = []
  examples.value = false
  unavailableCovers.value.clear()
  searchQuery.value = ''
  file.value = null
  resumableFile.value = null
  resumableChunks.value = { done: 0, total: 0 }
  uploading.value = false
  localStorage.removeItem('user')
}

const logout = () => {
  if (hasAuthToken()) {
    apiRequest('/user/logout', { method: 'POST' }).catch(() => {})
  }
  resetSessionState()
  clearAuthToken()
  showMsg('已退出系统')
}

const handleAuthExpired = () => {
  resetSessionState()
  showMsg('登录状态已失效，请重新登录', true)
  openAuthModal()
}

const handleOnline = () => {
  isOffline.value = false
  showMsg('网络已恢复，正在同步最新状态')
  if (currentUser.value) fetchList()
}

const handleOffline = () => {
  isOffline.value = true
  showMsg('网络已断开：上传会自动重试，后台任务会在恢复后继续', true)
}

// 上传中误关标签页会白丢已传分片，这里让浏览器先问一句。
const handleBeforeUnload = event => {
  if (!uploading.value) return
  event.preventDefault()
  event.returnValue = ''
}

watch(showAuthModal, async open => {
  if (open) {
    await nextTick()
    authPanel.value?.querySelector('input')?.focus()
  }
  document.body.classList.toggle('overlay-open', open)
})

watch(() => sidebar.value.visible, async visible => {
  if (visible) {
    focusBeforeSidebar = document.activeElement
    await nextTick()
    window.scrollTo({ top: 0 })
    sidebarPanel.value?.focus({ preventScroll: true })
    return
  }
  restoreFocus(focusBeforeSidebar)
  focusBeforeSidebar = null
})

// 长任务给一个时间锚点，用户才不会怀疑是不是卡死了。
watch(() => sidebar.value.loading, loading => {
  clearInterval(elapsedTimer)
  elapsedTimer = null
  elapsedSeconds.value = 0
  if (!loading) return
  const startedAt = Date.now()
  elapsedTimer = setInterval(() => {
    elapsedSeconds.value = Math.floor((Date.now() - startedAt) / 1000)
  }, 1000)
})

onMounted(() => {
  window.addEventListener('auth-expired', handleAuthExpired)
  window.addEventListener('keydown', handleKeydown)
  window.addEventListener('online', handleOnline)
  window.addEventListener('offline', handleOffline)
  window.addEventListener('beforeunload', handleBeforeUnload)
  if (demo) {
    openAgent(demo)
    showDemoResult()
    return
  }
  const savedUser = localStorage.getItem('user')
  if (savedUser && hasAuthToken()) {
    try {
      currentUser.value = JSON.parse(savedUser)
    } catch(e) {}
  }
  fetchList({ notify: Boolean(currentUser.value) })
})
onUnmounted(() => {
  window.removeEventListener('auth-expired', handleAuthExpired)
  window.removeEventListener('keydown', handleKeydown)
  window.removeEventListener('online', handleOnline)
  window.removeEventListener('offline', handleOffline)
  window.removeEventListener('beforeunload', handleBeforeUnload)
  clearTimeout(messageTimer)
  clearInterval(elapsedTimer)
  uploadAbort.value?.abort()
  document.body.classList.remove('overlay-open')
  taskStreams.stopAll()
})
</script>
