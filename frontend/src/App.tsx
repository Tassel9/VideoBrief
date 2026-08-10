import {
  AlertCircle,
  Bot,
  CheckCircle2,
  ChevronRight,
  FileAudio,
  FileImage,
  FileText,
  Globe,
  Loader2,
  Plus,
  Send,
  Sparkles,
  Video,
  X,
} from 'lucide-react'
import { type ChangeEvent, type DragEvent, type FormEvent, type KeyboardEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { DownloadCard, type GeneratedFile } from './components/DownloadCard'
import { ErrorBoundary } from './components/ErrorBoundary'
import { ThinkingPanel } from './components/ThinkingPanel'
import { HumanGatePanel } from './components/HumanGatePanel'
import { EvidenceBoardPanel } from './components/EvidenceBoardPanel'
import TaskPanel from './components/TaskPanel'
import MediaLibraryPanel from './components/MediaLibraryPanel'
import { ConfigPanel, ConversationList, type Conversation } from './components/sidebar'
import type { PromptTemplate } from './components/sidebar/ConfigPanel'
import {
  DepthSelector,
  CustomModelForm,
  type DepthMode,
  ModelSelector,
  type ModelType,
  PermissionSelector,
  type PermissionLevel,
} from './components/controls'
import {
  ApiError,
  type ChatResponse,
  type ChatStreamEvent,
  type AgentRun,
  type Document,
  type DocumentTask,
  type DocumentStatus,
  type MediaExtractionResponse,
  type MediaUploadResponse,
  type ModelInfo,
  type PermissionApproval,
  type SourceItem,
  type ToolTrace,
  type TraceSummary,
  type TraceSummaryStep,
  approvePermission,
  attachDocumentToConversation,
  chatWithDocument,
  denyPermission,
  getDocument,
  getDocumentTask,
  getMediaTask,
  listDocuments,
  listModels,
  normalizeTaskStatus,
  registerCustomModel,
  streamChat,
  streamChatWithDocument,
  uploadDocument,
  uploadMedia,
} from './api/docflow'

/* ──── 类型 ──── */

type Message = {
  id: string
  role: 'user' | 'assistant'
  content: string
  traceSummary?: TraceSummary
  pendingApprovals?: PermissionApproval[]
  modelUsed?: string | null
  modelAuto?: boolean | null
  modelFallback?: boolean
  modelRoute?: ChatResponse['model_route']
  modelFallbackFrom?: string | null
  modelFallbackReason?: string | null
  generation?: ChatResponse['generation']
  reasoningContent?: string | null
  isStreaming?: boolean
  /** 思考耗时（毫秒），流式完成后由 done 事件填充 */
  thinkingDurationMs?: number
  generatedFile?: GeneratedFile | null
  sources?: SourceItem[]
}

type UploadItem = {
  id: string
  fileName: string
  kind: 'document' | 'media'
  status: string
  detail?: string
  ragIndexed?: boolean
  mediaId?: string
  extractionId?: string
  docId?: string
  taskId?: string
  stage?: string
  progress?: number
}

/* ──── 常量 ──── */

const CONVERSATIONS_STORAGE_KEY = 'docflow_conversations'
const MODEL_TYPE_STORAGE_KEY = 'docflow_model_type'
const REASONING_STREAMING_ENABLED = ['1', 'true', 'yes', 'on'].includes(
  String(import.meta.env.VITE_REASONING_STREAMING_ENABLED ?? '').toLowerCase(),
)
const HITL_UI_ENABLED = ['1', 'true', 'yes', 'on'].includes(
  String(import.meta.env.VITE_HITL_UI_ENABLED ?? '').toLowerCase(),
)

const quickActions = [
  { label: '文档总结', prompt: '请总结当前材料的核心内容、关键结论和待办事项。', icon: Sparkles },
  { label: '风险审查', prompt: '请审查当前材料中的风险点，并按严重程度排序。', icon: Sparkles },
  { label: '会议纪要', prompt: '请把当前材料整理成会议纪要，包含议题、结论和行动项。', icon: Sparkles },
  { label: '关键词抽取', prompt: '请抽取当前材料的关键词、实体和主题。', icon: Sparkles },
  { label: '文档纠错', prompt: '请检查当前材料的错别字、病句和表达问题。', icon: Sparkles },
  { label: '多模态分析', prompt: '请结合当前文档和已上传的媒体材料进行分析，并列出证据来源。', icon: FileImage },
]

const supportedDocumentExtensions = ['txt', 'md', 'json', 'pdf', 'docx', 'pptx']
const supportedMediaExtensions = ['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'mp3', 'wav', 'm4a', 'aac', 'ogg', 'flac', 'mp4', 'mov', 'avi', 'mkv', 'webm', 'm4v']
const documentTypeLabel = '.txt / .md / .json / .pdf / .docx / .pptx'
const documentAccept = '.txt,.md,.json,.pdf,.docx,.pptx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.presentationml.presentation'

/* ──── 工具函数 ──── */

function preferredDocument(items: Document[]): Document | null {
  return items.find((item) => item.status === 'ready') ?? items[0] ?? null
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function loadConversations(): Conversation[] {
  try {
    const raw = localStorage.getItem(CONVERSATIONS_STORAGE_KEY)
    return raw ? JSON.parse(raw) : []
  } catch {
    return []
  }
}

function saveConversations(convs: Conversation[]) {
  try {
    localStorage.setItem(CONVERSATIONS_STORAGE_KEY, JSON.stringify(convs))
  } catch {
    // 静默忽略存储失败
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function extractPendingApprovals(traces: ToolTrace[]): PermissionApproval[] {
  const approvals: PermissionApproval[] = []
  for (const trace of traces) {
    const data = trace.result_data
    const items = Array.isArray(data) ? data : [data]
    for (const item of items) {
      if (!isRecord(item) || typeof item.approval_id !== 'string') {
        continue
      }
      approvals.push({
        approval_id: item.approval_id,
        tool_name: trace.tool_name,
        params: trace.params ?? {},
        context: {},
        request_id: trace.request_id,
        user_id: trace.user_id,
        conv_id: trace.conv_id,
        approval_message: typeof item.message === 'string' ? item.message : '需要审批后继续执行。',
        status: typeof item.approval_status === 'string' ? item.approval_status : 'pending',
        denied_reason: '',
        created_at: '',
        expires_at: '',
      })
    }
  }
  return approvals
}

const CONV_MESSAGES_PREFIX = 'docflow_conv_msgs_'

function loadConversationMessages(convId: string): Message[] {
  try {
    const raw = localStorage.getItem(CONV_MESSAGES_PREFIX + convId)
    return raw ? JSON.parse(raw) : []
  } catch {
    return []
  }
}

function saveConversationMessages(convId: string, msgs: Message[]) {
  try {
    localStorage.setItem(CONV_MESSAGES_PREFIX + convId, JSON.stringify(msgs))
  } catch {
    // 静默忽略存储失败（如超出配额）
  }
}

function removeConversationMessages(convId: string) {
  try {
    localStorage.removeItem(CONV_MESSAGES_PREFIX + convId)
  } catch {
    // 静默忽略
  }
}

/* ──── App 组件 ──── */

function App() {
  const documentInputRef = useRef<HTMLInputElement>(null)
  const [showTaskPanel, setShowTaskPanel] = useState(false)
  const [showMediaPanel, setShowMediaPanel] = useState(false)
  const [coordinationRunId, setCoordinationRunId] = useState<string | null>(null)
  const imageInputRef = useRef<HTMLInputElement>(null)
  const audioInputRef = useRef<HTMLInputElement>(null)
  const videoInputRef = useRef<HTMLInputElement>(null)

  const [documents, setDocuments] = useState<Document[]>([])
  const [currentDoc, setCurrentDoc] = useState<Document | null>(null)
  const [activeDocs, setActiveDocs] = useState<Document[]>([])
  const [uploads, setUploads] = useState<UploadItem[]>([])
  const [messages, setMessages] = useState<Message[]>([])
  const handleHitlRunCompleted = useCallback((run: AgentRun) => {
    const result = run.result && typeof run.result === 'object' ? run.result as Record<string, unknown> : {}
    const content = typeof result.content === 'string'
      ? result.content
      : run.status === 'succeeded'
        ? `运行 ${run.run_id} 已完成${run.result_ref ? `，结果引用：${run.result_ref}` : ''}。`
        : `运行 ${run.run_id} ${run.status}：${run.error ?? '未返回详细原因'}`
    setMessages((items) => items.some((item) => item.id === `hitl-${run.run_id}`)
      ? items
      : [...items, { id: `hitl-${run.run_id}`, role: 'assistant', content }])
  }, [])
  const [input, setInput] = useState('')
  const [convId, setConvId] = useState<string | undefined>()
  const convIdRef = useRef<string | undefined>(undefined)
  const [isSending, setIsSending] = useState(false)
  const [notice, setNotice] = useState('')
  const [uploadMenuOpen, setUploadMenuOpen] = useState(false)
  const [showRecentSubmenu, setShowRecentSubmenu] = useState(false)
  const [webSearchEnabled, setWebSearchEnabled] = useState(false)
  const [answerMode, setAnswerMode] = useState<DepthMode>('standard')
  const [modelType, setModelType] = useState<ModelType>(() => {
    try {
      return localStorage.getItem(MODEL_TYPE_STORAGE_KEY) || 'auto'
    } catch {
      return 'auto'
    }
  })
  const [permissionLevel, setPermissionLevel] = useState<PermissionLevel>('default')
  const [sendPhase, setSendPhase] = useState<string>('')
  const [conversations, setConversations] = useState<Conversation[]>(loadConversations)
  const [currentConversationId, setCurrentConversationId] = useState<string | undefined>()
  const [models, setModels] = useState<ModelInfo[]>([])
  const [customModelOpen, setCustomModelOpen] = useState(false)

  /* ──── 持久化对话列表 ──── */
  useEffect(() => {
    saveConversations(conversations)
  }, [conversations])

  useEffect(() => {
    convIdRef.current = convId ?? currentConversationId
  }, [convId, currentConversationId])

  /* ──── 持久化模型选择 ──── */
  useEffect(() => {
    try {
      localStorage.setItem(MODEL_TYPE_STORAGE_KEY, modelType)
    } catch {
      // 静默忽略
    }
  }, [modelType])

  /* ──── 持久化当前对话消息（自动跟随 messages 变化保存） ──── */
  useEffect(() => {
    if (currentConversationId) {
      saveConversationMessages(currentConversationId, messages)
    }
  }, [messages, currentConversationId])

  /* ──── 加载文档列表 ──── */
  useEffect(() => {
    let active = true
    let retries = 0
    const maxRetries = 5

    const loadDocs = async () => {
      try {
        // 使用 user scope 确保刷新后也能显示所有已上传文档
        // session scope 需要 convId，但刷新后 convId 可能未恢复
        const items = await listDocuments({ scope: 'user' })
        if (!active) return
        setDocuments(items)
        setCurrentDoc((doc) => {
          if (!doc?.doc_id) return null
          return items.find((item) => item.doc_id === doc.doc_id) ?? doc
        })
        setNotice('')
      } catch (error: unknown) {
        if (!active) return
        if (retries < maxRetries) {
          retries++
          setTimeout(loadDocs, Math.min(2000 * retries, 10000))
          return
        }
        setNotice(errorMessage(error))
      }
    }

    loadDocs()
    return () => { active = false }
  }, [])

  /* ──── 加载模型列表 ──── */
  useEffect(() => {
    let active = true
    listModels()
      .then((res) => {
        if (active && res.models) setModels(res.models)
      })
      .catch(() => {
        // 静默忽略，使用空模型列表（仅显示 Auto）
      })
    return () => { active = false }
  }, [])

  // Phase 1: 用 useEffect 驱动 sendPhase 定时器（替代 setTimeout），
  // 确保状态更新受 React 调度器管理，避免与 ReactMarkdown 并发渲染冲突。
  useEffect(() => {
    if (!isSending) {
      return
    }
    // t=0：已由 handleChatSubmit 设为 '检索'
    const timer1 = window.setTimeout(() => setSendPhase('整理证据'), 1500)
    const timer2 = window.setTimeout(() => setSendPhase('思考'), 3000)
    const timer3 = window.setTimeout(() => setSendPhase('生成'), 5000)
    return () => {
      window.clearTimeout(timer1)
      window.clearTimeout(timer2)
      window.clearTimeout(timer3)
    }
  }, [isSending])

  async function handleDocumentInput(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? [])
    event.target.value = ''
    await processDocumentFiles(files)
  }

  async function handleMediaInput(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? [])
    event.target.value = ''
    await processMediaFiles(files)
  }

  async function processDroppedFiles(files: File[]) {
    setUploadMenuOpen(false)
    const documentFiles = files.filter(isDocumentFile)
    const mediaFiles = files.filter(isMediaFile)
    const unsupported = files.filter((file) => !isDocumentFile(file) && !isMediaFile(file))

    if (unsupported.length) {
      setNotice(`暂不支持 ${unsupported.map((file) => file.name).join(', ')}`)
    }
    await processDocumentFiles(documentFiles)
    await processMediaFiles(mediaFiles)
  }

  async function processDocumentFiles(files: File[]) {
    if (!files.length) {
      return
    }
    setUploadMenuOpen(false)
    for (const file of files) {
      await processDocumentFile(file)
    }
  }

  function conversationTitleFrom(text: string): string {
    return text.length > 30 ? text.slice(0, 30) + '...' : text
  }

  function createConversationRecord(id: string, titleSeed = ''): Conversation {
    const now = new Date().toISOString()
    return {
      id,
      title: titleSeed ? conversationTitleFrom(titleSeed) : '新对话',
      createdAt: now,
      updatedAt: now,
      messageCount: 0,
    }
  }

  function ensureConversationId(titleSeed = ''): string {
    const existing = convIdRef.current ?? convId ?? currentConversationId
    if (existing) {
      if (convId !== existing) setConvId(existing)
      if (currentConversationId !== existing) setCurrentConversationId(existing)
      convIdRef.current = existing
      return existing
    }

    const newConvId = crypto.randomUUID()
    const newConv = createConversationRecord(newConvId, titleSeed)
    convIdRef.current = newConvId
    setConvId(newConvId)
    setCurrentConversationId(newConvId)
    setConversations((prev) => [newConv, ...prev])
    saveConversationMessages(newConvId, [])
    return newConvId
  }

  function rememberDocumentInWorkspace(doc: Document) {
    setCurrentDoc(doc)
    setActiveDocs((prev) => (
      prev.some(d => d.doc_id === doc.doc_id)
        ? prev.map((item) => (item.doc_id === doc.doc_id ? doc : item))
        : [...prev, doc]
    ))
    setDocuments((items) => [doc, ...items.filter((item) => item.doc_id !== doc.doc_id)])
  }

  async function ensureDocumentAttached(doc: Document, activeConvId: string): Promise<Document> {
    const attached = await attachDocumentToConversation(doc.doc_id, activeConvId)
    const nextDoc = { ...doc, ...attached, doc_id: attached.doc_id || doc.doc_id }
    rememberDocumentInWorkspace(nextDoc)
    return nextDoc
  }

  function selectedReadyDocument(): Document | undefined {
    if (currentDoc?.status === 'ready') return currentDoc
    return activeDocs.find((doc) => doc.status === 'ready')
  }

  async function addRecentDocument(doc: Document) {
    setUploadMenuOpen(false)
    setShowRecentSubmenu(false)
    setNotice('')
    try {
      const activeConvId = ensureConversationId()
      await ensureDocumentAttached(doc, activeConvId)
    } catch (error) {
      setNotice(errorMessage(error))
    }
  }

  function removeActiveDocument(docId: string) {
    const remainingDocs = activeDocs.filter((doc) => doc.doc_id !== docId)
    setActiveDocs(remainingDocs)
    setCurrentDoc((doc) => (doc?.doc_id === docId ? preferredDocument(remainingDocs) : doc))
  }

  async function loadConversationDocuments(nextConvId: string) {
    try {
      const items = await listDocuments({ scope: 'session', convId: nextConvId })
      const readyDocs = items.filter((doc) => doc.status === 'ready')
      setActiveDocs(readyDocs)
      setCurrentDoc(preferredDocument(readyDocs))
    } catch (error) {
      setActiveDocs([])
      setCurrentDoc(null)
      setNotice(errorMessage(error))
    }
  }

  async function processDocumentFile(file: File) {
    const uploadId = crypto.randomUUID()
    setUploads((items) => [
      { id: uploadId, fileName: file.name, kind: 'document', status: 'queued', detail: '等待检查' },
      ...items,
    ])

    const ext = extensionOf(file.name)
    if (!supportedDocumentExtensions.includes(ext)) {
      const detail = `暂不支持读取，当前支持 ${documentTypeLabel}`
      updateUpload(uploadId, { status: 'failed', detail })
      setNotice(`文档上传支持 ${documentTypeLabel}；旧版 .doc / .ppt 暂未接入。`)
      return
    }
    if (file.size > 10 * 1024 * 1024) {
      updateUpload(uploadId, { status: 'failed', detail: '超过 10MB' })
      setNotice('文档上传限制为 10MB')
      return
    }

    setNotice('')
    updateUpload(uploadId, { status: 'queued', detail: '等待入库' })

    try {
      const activeConvId = ensureConversationId()
      const response = await uploadDocument(file, { convId: activeConvId })
      const nextDoc: Document = {
        doc_id: response.doc_id,
        title: response.title,
        original_filename: file.name,
        file_type: response.file_type,
        status: response.status,
        chunk_count: 0,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      }
      rememberDocumentInWorkspace(nextDoc)
      updateUpload(uploadId, { status: 'processing', detail: `task ${shortId(response.task_id)}`, docId: response.doc_id })
      void pollDocumentTask(response.task_id, response.doc_id, uploadId, activeConvId)
    } catch (error) {
      updateUpload(uploadId, { status: 'failed', detail: errorMessage(error) })
      setNotice(errorMessage(error))
    }
  }

  async function pollDocumentTask(taskId: string, docId: string, uploadId: string, activeConvId: string) {
    for (let attempt = 0; attempt < 90; attempt += 1) {
      await wait(1400)
      try {
        const task = await getDocumentTask(taskId, { convId: activeConvId })
        const nextStatus = normalizeTaskStatus(task)
        const detail = nextStatus === 'failed'
          ? documentTaskFailureDetail(task)
          : task.error_message || `${Math.max(0, Math.min(100, task.progress))}%`
        updateDocumentStatus(docId, nextStatus)
        updateUpload(uploadId, {
          status: nextStatus === 'ready' ? 'ready' : nextStatus,
          detail,
        })

        if (nextStatus === 'ready') {
          const doc = await getDocument(docId, { convId: activeConvId })
          rememberDocumentInWorkspace(doc)
          updateUpload(uploadId, { status: 'ready', detail: `${doc.chunk_count} chunks` })
          return
        }

        if (nextStatus === 'failed') {
          setNotice(detail)
          return
        }
      } catch (error) {
        updateUpload(uploadId, { status: 'failed', detail: errorMessage(error) })
        return
      }
    }
    // 轮询超时：尝试最后一次查询真实状态
    try {
      const task = await getDocumentTask(taskId, { convId: activeConvId })
      const finalStatus = normalizeTaskStatus(task)
      if (finalStatus === 'ready') {
        const doc = await getDocument(docId, { convId: activeConvId })
        rememberDocumentInWorkspace(doc)
        updateUpload(uploadId, { status: 'ready', detail: `${doc.chunk_count} chunks` })
        return
      }
      if (finalStatus === 'failed') {
        updateUpload(uploadId, { status: 'failed', detail: documentTaskFailureDetail(task) })
        return
      }
    } catch { /* 最终状态查询失败，使用超时兜底 */ }
    updateUpload(uploadId, { status: 'failed', detail: '处理超时，请刷新页面查看状态或重新上传' })
  }

  async function processMediaFiles(files: File[]) {
    if (!files.length) {
      return
    }
    setUploadMenuOpen(false)
    const activeConvId = ensureConversationId()
    const boundDocId = currentDoc?.status === 'ready' ? currentDoc.doc_id : undefined

    if (!boundDocId) {
      setNotice('媒体已上传到全局材料；选择一个 ready 文档后上传会自动绑定到该文档。')
    } else {
      setNotice('')
    }

    for (const file of files) {
      const uploadId = crypto.randomUUID()
      const video = isVideoFile(file)

      if (!isMediaFile(file)) {
        setUploads((items) => [
          { id: uploadId, fileName: file.name, kind: 'media', status: 'failed', detail: '不是支持的媒体文件', docId: boundDocId },
          ...items,
        ])
        continue
      }
      if (file.size > 500 * 1024 * 1024) {
        setUploads((items) => [
          { id: uploadId, fileName: file.name, kind: 'media', status: 'failed', detail: '超过 500MB', docId: boundDocId },
          ...items,
        ])
        continue
      }

      setUploads((items) => [
        {
          id: uploadId,
          fileName: file.name,
          kind: 'media',
          status: 'processing',
          detail: video ? '视频抽取排队中' : boundDocId ? '抽取并绑定当前文档' : '抽取到全局材料',
          docId: boundDocId,
        },
        ...items,
      ])

      try {
        const response = await uploadMedia(file, { docId: boundDocId, convId: activeConvId })
        if (isVideoUploadResponse(response)) {
          updateUpload(uploadId, {
            status: response.status,
            detail: response.deduplicated ? '已复用相同视频的处理任务' : mediaStageLabel(response.stage),
            mediaId: response.media_id,
            taskId: response.task_id,
            stage: response.stage,
            progress: response.progress,
          })
          void pollMediaTask(uploadId, response.task_id, activeConvId)
        } else {
          updateUpload(uploadId, mediaUploadPatch(response))
        }
      } catch (error) {
        updateUpload(uploadId, { status: 'failed', detail: errorMessage(error) })
        setNotice(errorMessage(error))
      }
    }
  }

  async function pollMediaTask(uploadId: string, taskId: string, activeConvId: string) {
    for (let attempt = 0; attempt < 360; attempt += 1) {
      await wait(2000)
      try {
        const task = await getMediaTask(taskId, { convId: activeConvId })
        const progress = Math.round(Math.max(0, Math.min(1, task.progress)) * 100)
        updateUpload(uploadId, {
          status: task.status === 'completed' ? 'ready' : task.status,
          stage: task.stage,
          progress: task.progress,
          detail: task.status === 'failed'
            ? task.error || '视频处理失败，可在媒体库重试'
            : `${mediaStageLabel(task.stage)} · ${progress}%`,
        })
        if (task.status === 'completed') {
          updateUpload(uploadId, { status: 'ready', detail: '时间线已生成，可用于对话分析' })
          return
        }
        if (task.status === 'failed' || task.status === 'cancelled') {
          return
        }
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) {
          updateUpload(uploadId, { status: 'failed', detail: '视频任务不存在' })
          return
        }
      }
    }
    updateUpload(uploadId, { detail: '任务仍在后台运行，请在媒体库查看' })
  }

  async function handleChatSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const message = input.trim()
    if (!message || isSending) {
      return
    }

    const activeConvId = ensureConversationId(message)
    const targetDoc = selectedReadyDocument()
    setIsSending(true)
    setNotice('')
    setSendPhase(targetDoc ? '绑定材料' : '检索')

    try {
      const attachedDoc = targetDoc ? await ensureDocumentAttached(targetDoc, activeConvId) : undefined
      const targetDocId = attachedDoc?.doc_id
      const userMessage: Message = { id: crypto.randomUUID(), role: 'user', content: message }
      setMessages((items) => [...items, userMessage])
      setInput('')
      setSendPhase('检索')

      if (REASONING_STREAMING_ENABLED) {
        const assistantId = crypto.randomUUID()
        let streamDone = false
        let thinkingStartTime = 0
        setMessages((items) => [
          ...items,
          { id: assistantId, role: 'assistant', content: '', reasoningContent: '', isStreaming: true },
        ])

        const onStreamEvent = (event: ChatStreamEvent) => {
          if (event.type === 'thinking_start') {
            thinkingStartTime = performance.now()
            setSendPhase('思考')
          }
          if (event.type === 'thinking_delta') {
            if (!thinkingStartTime) thinkingStartTime = performance.now()
            setSendPhase('思考')
          }
          if (event.type === 'thinking_delta' && event.delta) {
            setMessages((items) => items.map((item) => (
              item.id === assistantId
                ? { ...item, reasoningContent: `${item.reasoningContent ?? ''}${event.delta}` }
                : item
            )))
          }
          if (event.type === 'thinking_end') {
            const duration = thinkingStartTime > 0 ? Math.round(performance.now() - thinkingStartTime) : 0
            setMessages((items) => items.map((item) => (
              item.id === assistantId
                ? { ...item, thinkingDurationMs: duration }
                : item
            )))
          }
          if (event.type === 'answer_start' || event.type === 'answer_delta') {
            setSendPhase('生成')
          }
          if (event.type === 'answer_delta' && event.delta) {
            setMessages((items) => items.map((item) => (
              item.id === assistantId
                ? { ...item, content: `${item.content}${event.delta}` }
                : item
            )))
          }
          if (event.type === 'done') {
            streamDone = true
            if (event.run_id) setCoordinationRunId(event.run_id)
            const newConvId = event.conv_id ?? activeConvId
            if (newConvId) {
              convIdRef.current = newConvId
              setConvId(newConvId)
              setCurrentConversationId(newConvId)
              upsertConversation(newConvId, message)
            }
            const finalDuration = thinkingStartTime > 0 ? Math.round(performance.now() - thinkingStartTime) : 0
            setMessages((items) => items.map((item) => (
              item.id === assistantId
                ? {
                    ...item,
                    content: typeof event.content === 'string' ? event.content : item.content,
                    traceSummary: event.trace_summary,
                    reasoningContent: event.reasoning_content ?? item.reasoningContent,
                    thinkingDurationMs: item.thinkingDurationMs || finalDuration,
                    generatedFile: event.generated_file ?? item.generatedFile,
                    sources: event.sources ?? item.sources,
                    isStreaming: false,
                  }
                : item
            )))
          }
          if (event.type === 'run_interrupted') {
            streamDone = true
            if (event.run_id) setCoordinationRunId(event.run_id)
            setNotice(`运行 ${event.run_id ?? ''} 正在等待人工决策，请在审批卡片中处理。`)
            setMessages((items) => items.map((item) => (
              item.id === assistantId
                ? {
                    ...item,
                    content: typeof event.content === 'string' ? event.content : '运行正在等待人工决策。',
                    isStreaming: false,
                  }
                : item
            )))
          }
          if (event.type === 'error') {
            throw new Error(event.message || '流式请求失败')
          }
        }

        if (targetDocId) {
          // 有当前文档 → 文档对话（RAG 限定该文档）
          await streamChatWithDocument({
            message,
            docId: targetDocId,
            convId: activeConvId,
            userId: 'web-user',
            answerMode,
            modelType,
            autoPolicy: undefined,
            permissionLevel,
            webSearchEnabled,
          }, onStreamEvent)
        } else {
          // 无当前文档 → 通用对话（不注入任何文档上下文）
          await streamChat({
            message,
            convId: activeConvId,
            userId: 'web-user',
            modelType,
            autoPolicy: undefined,
            permissionLevel,
            webSearchEnabled,
          }, onStreamEvent)
        }

        if (!streamDone) {
          setMessages((items) => items.map((item) => (
            item.id === assistantId ? { ...item, isStreaming: false } : item
          )))
        }
        return
      }

      const response: ChatResponse = await chatWithDocument({
        message, docId: targetDocId, convId: activeConvId, topK: 4,
        answerMode, modelType, permissionLevel, webSearchEnabled,
      })
      // 防御性状态更新：防止 API 返回异常数据导致渲染崩溃
      try {
        const newConvId = response.conv_id || activeConvId
        const traces = Array.isArray(response.tool_traces) ? response.tool_traces : []
        convIdRef.current = newConvId
        setConvId(newConvId)
        setCurrentConversationId(newConvId)
        if (response.status === 'waiting_human') {
          setNotice(`运行 ${response.run_id ?? ''} 正在等待人工决策，请在审批卡片中处理。`)
        }
        if (response.run_id) setCoordinationRunId(response.run_id)
        setMessages((items) => [
          ...items,
          {
            id: crypto.randomUUID(),
            role: 'assistant',
            content: typeof response.response === 'string' ? response.response : String(response.response ?? ''),
            traceSummary: response.trace_summary,
            pendingApprovals: extractPendingApprovals(traces),
            modelUsed: response.model_used,
            modelAuto: response.model_auto,
            modelFallback: response.model_fallback,
            modelRoute: response.model_route,
            modelFallbackFrom: response.model_fallback_from,
            modelFallbackReason: response.model_fallback_reason,
            generation: response.generation ?? response.trace_summary?.generation ?? null,
            reasoningContent: response.reasoning_content,
            generatedFile: response.generated_file ?? null,
            sources: response.sources,
          },
        ])
        // 更新对话历史
        upsertConversation(newConvId, message)
      } catch (stateError) {
        console.error('[VideoBrief] 状态更新异常:', stateError)
        setNotice('回答渲染失败，请重试。如持续出现请刷新页面。')
        setMessages((items) => [
          ...items,
          {
            id: crypto.randomUUID(),
            role: 'assistant',
            content: `回答已生成但渲染失败：${errorMessage(stateError)}`,
          },
        ])
      }
    } catch (error) {
      const messageText = errorMessage(error)
      setNotice(messageText)
      setMessages((items) => items.map((item) => (
        item.isStreaming ? { ...item, isStreaming: false } : item
      )))
      setMessages((items) => [
        ...items,
        { id: crypto.randomUUID(), role: 'assistant', content: `请求失败：${messageText}` },
      ])
    } finally {
      setIsSending(false)
      setSendPhase('')
    }
  }

  function handleComposerDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
    const files = Array.from(event.dataTransfer.files ?? [])
    void processDroppedFiles(files)
  }

  function handleComposerDragOver(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
  }

  function handleTextareaKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      event.currentTarget.form?.requestSubmit()
    }
  }

  function upsertConversation(convId: string, firstMessage: string) {
    setConversations((prev) => {
      const existing = prev.find((c) => c.id === convId)
      const title = conversationTitleFrom(firstMessage)
      const now = new Date().toISOString()
      if (existing) {
        const shouldRetitle = existing.messageCount === 0 || existing.title === '新对话'
        return prev.map((c) => c.id === convId ? {
          ...c,
          title: shouldRetitle ? title : c.title,
          updatedAt: now,
          messageCount: c.messageCount + 1,
        } : c)
      }
      return [{ id: convId, title, createdAt: now, updatedAt: now, messageCount: 1 }, ...prev]
    })
  }

  /* ──── 对话历史操作 ──── */

  function handleSelectConversation(conv: Conversation) {
    setCoordinationRunId(null)
    setCurrentConversationId(conv.id)
    setConvId(conv.id)
    convIdRef.current = conv.id
    const savedMessages = loadConversationMessages(conv.id)
    setMessages(savedMessages)
    // 切换对话时清除当前文档绑定，防止跨对话意外引用其他会话的文档
    setCurrentDoc(null)
    setActiveDocs([])
    void loadConversationDocuments(conv.id)
    setNotice(
      savedMessages.length > 0
        ? `已切换到对话：${conv.title}`
        : `已切换到对话：${conv.title}（无历史消息）`
    )
  }

  function handleDeleteConversation(convId: string) {
    setConversations((prev) => prev.filter((c) => c.id !== convId))
    removeConversationMessages(convId)
    if (currentConversationId === convId) {
      setCurrentConversationId(undefined)
      setConvId(undefined)
      convIdRef.current = undefined
      setMessages([])
      setCurrentDoc(null)
      setActiveDocs([])
    }
  }

  function startNewTask() {
    setCoordinationRunId(null)
    const newConvId = crypto.randomUUID()
    const newConv = createConversationRecord(newConvId)
    convIdRef.current = newConvId
    setConversations((prev) => [newConv, ...prev])
    setCurrentConversationId(newConvId)
    setConvId(newConvId)
    setMessages([])
    saveConversationMessages(newConvId, [])
    // 清除当前文档上下文（新对话默认无文档绑定），但保留已上传的文档列表供后续选择
    setCurrentDoc(null)
    setActiveDocs([])
    setWebSearchEnabled(false)
    setNotice('')
    setAnswerMode('standard')
    setSendPhase('')
  }

  function updateUpload(id: string, patch: Partial<UploadItem>) {
    setUploads((items) => items.map((item) => (item.id === id ? { ...item, ...patch } : item)))
  }

  function removeUpload(id: string) {
    const item = uploads.find((upload) => upload.id === id)
    setUploads((items) => items.filter((upload) => upload.id !== id))
    if (item?.kind === 'document' && item.docId) {
      removeDocumentFromWorkspace(item.docId)
    }
  }

  function removeDocumentFromWorkspace(docId: string) {
    const remainingDocs = documents.filter((doc) => doc.doc_id !== docId)
    setDocuments(remainingDocs)
    setUploads((items) => items.filter((upload) => upload.docId !== docId))
    setCurrentDoc((doc) => (doc?.doc_id === docId ? preferredDocument(remainingDocs) : doc))
    setActiveDocs((items) => items.filter((doc) => doc.doc_id !== docId))
    setMessages([])
    setConvId(undefined)
    convIdRef.current = undefined
    setInput('')
  }

  function updateDocumentStatus(docId: string, status: DocumentStatus) {
    setCurrentDoc((doc) => (doc?.doc_id === docId ? { ...doc, status } : doc))
    setDocuments((items) => items.map((item) => (item.doc_id === docId ? { ...item, status } : item)))
  }

  const builtinTemplates = useMemo<PromptTemplate[]>(() =>
    quickActions.map((action) => ({
      id: `builtin-${action.label}`,
      name: action.label,
      prompt: action.prompt,
      isBuiltin: true,
    })),
    []
  )

  async function handleRegisterCustomModel(model: Parameters<typeof registerCustomModel>[0]) {
    const response = await registerCustomModel(model)
    setModels((items) => [response.model, ...items.filter((item) => item.name !== response.model.name)])
    setModelType(response.model.name)
    setNotice(`已添加自定义模型：${response.model.name}`)
  }

  /* ──── 渲染 ──── */

  return (
    <div className="min-h-screen bg-zinc-100 text-zinc-950">
      <div className="grid min-h-screen grid-cols-1 lg:grid-cols-[280px_minmax(0,1fr)]">
        {/* ====== 左侧边栏 ====== */}
        <aside className="border-b border-zinc-200 bg-white lg:sticky lg:top-0 lg:h-screen lg:border-b-0 lg:border-r">
          <div className="flex h-full flex-col">
            {/* 品牌区 */}
            <div className="border-b border-zinc-200 px-5 py-4">
              <div className="flex items-center gap-3">
                <div className="flex size-9 items-center justify-center rounded-md bg-zinc-950 text-white">
                  <Bot className="size-5" />
                </div>
                <div>
                  <p className="text-sm font-semibold">VideoBrief</p>
                  <p className="text-xs text-zinc-500">Multimodal Agent</p>
                </div>
              </div>
            </div>

            {/* 新建任务 */}
            <div className="px-4 pt-4">
              <button
                type="button"
                onClick={startNewTask}
                className="flex h-10 w-full items-center justify-center gap-2 rounded-md bg-zinc-950 px-3 text-sm font-medium text-white transition hover:bg-zinc-800"
              >
                <Plus className="size-4" />
                新建任务
              </button>
            </div>

            {/* 上半部分：配置区 */}
            <div className="mt-4 flex-shrink-0">
              <h2 className="px-4 pb-2 text-xs font-semibold uppercase tracking-wide text-zinc-400">配置</h2>
              <ConfigPanel
                builtinTemplates={builtinTemplates}
                onPickPrompt={setInput}
                docId={currentDoc?.doc_id}
                fileType={currentDoc?.file_type}
              />
            </div>

            {/* 下半部分：对话历史 */}
            <div className="mt-4 flex flex-1 flex-col overflow-hidden border-t border-zinc-100">
              <div className="flex items-center justify-between px-4 py-2.5">
                <h2 className="text-xs font-semibold uppercase tracking-wide text-zinc-400">对话历史</h2>
                <button
                  type="button" onClick={startNewTask}
                  className="flex size-5 items-center justify-center rounded text-zinc-400 transition hover:bg-zinc-100 hover:text-zinc-600"
                  title="新建对话"
                >
                  <Plus className="size-3.5" />
                </button>
              </div>
              <div className="flex-1 overflow-y-auto">
                <ConversationList
                  conversations={conversations}
                  currentId={currentConversationId}
                  onSelect={handleSelectConversation}
                  onDelete={handleDeleteConversation}
                />
              </div>
            </div>
          </div>
        </aside>

        {/* ====== 主内容区 ====== */}
        <main className="flex min-h-screen min-w-0 flex-col bg-zinc-50">
          <header className="flex items-center justify-between gap-4 border-b border-zinc-200 bg-white px-5 py-4">
            <div>
              <h1 className="text-xl font-semibold tracking-normal">VideoBrief</h1>
              <p className="mt-1 text-sm text-zinc-500">
                {currentDoc ? currentDoc.original_filename : '文档与多模态材料工作台'}
              </p>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => { setShowMediaPanel((visible) => !visible); setShowTaskPanel(false) }}
                className={`rounded border px-3 py-1.5 text-sm transition ${showMediaPanel ? 'border-zinc-800 bg-zinc-900 text-white' : 'border-zinc-200 text-zinc-700 hover:bg-zinc-50'}`}
              >
                {showMediaPanel ? '关闭媒体库' : '媒体库'}
              </button>
              <button
                type="button"
                onClick={() => { setShowTaskPanel((visible) => !visible); setShowMediaPanel(false) }}
                className={`rounded border px-3 py-1.5 text-sm transition ${showTaskPanel ? 'border-zinc-800 bg-zinc-900 text-white' : 'border-zinc-200 text-zinc-700 hover:bg-zinc-50'}`}
              >
                {showTaskPanel ? '关闭任务面板' : '后台任务'}
              </button>
            </div>
          </header>

          {showTaskPanel ? (
            <div className="max-h-[45vh] overflow-y-auto border-b border-zinc-200 bg-white">
              <TaskPanel />
            </div>
          ) : null}

          {showMediaPanel ? (
            <div className="max-h-[70vh] overflow-y-auto border-b border-zinc-200 bg-white">
              <MediaLibraryPanel convId={convId} refreshKey={uploads.map((item) => `${item.id}:${item.status}:${item.progress ?? 0}`).join('|')} />
            </div>
          ) : null}

          {notice ? (
            <div className="mx-5 mt-4 flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
              <AlertCircle className="mt-0.5 size-4 shrink-0" />
              <span>{notice}</span>
            </div>
          ) : null}

          <div className="flex-1 overflow-y-auto px-5 py-5">
            <EvidenceBoardPanel key={coordinationRunId ?? 'no-coordination-run'} runId={coordinationRunId} />
            <HumanGatePanel enabled={HITL_UI_ENABLED} onRunCompleted={handleHitlRunCompleted} />
            {messages.length === 0 ? (
              <EmptyWorkspace onPickPrompt={setInput} />
            ) : (
              <div className="mx-auto flex max-w-4xl flex-col gap-4">
                {messages.map((message) => (
                  <SafeMessageBubble key={message.id} message={message} />
                ))}
              </div>
            )}

          </div>

          {/* ====== 输入区域 ====== */}
          <form onSubmit={handleChatSubmit} className="border-t border-zinc-200 bg-white p-4">
            <div
              onDrop={handleComposerDrop} onDragOver={handleComposerDragOver}
              className="mx-auto max-w-4xl rounded-2xl border border-zinc-200 bg-white p-3 shadow-sm transition focus-within:border-zinc-400"
            >
              <input ref={documentInputRef} type="file" accept={documentAccept} className="hidden" multiple onChange={handleDocumentInput} />
              <input ref={imageInputRef} type="file" accept="image/*" className="hidden" multiple onChange={handleMediaInput} />
              <input ref={audioInputRef} type="file" accept="audio/*" className="hidden" multiple onChange={handleMediaInput} />
              <input ref={videoInputRef} type="file" accept="video/*" className="hidden" multiple onChange={handleMediaInput} />

              {activeDocs.length > 0 || webSearchEnabled || uploads.length > 0 ? (
                <div className="mb-2 flex gap-2 overflow-x-auto pb-1">
                  {/* 网页搜索开关 pill */}
                  {webSearchEnabled && (
                    <div className="flex max-w-[180px] shrink-0 items-center gap-2 rounded-md border border-blue-200 bg-blue-50 px-2 py-1.5">
                      <Globe className="size-4 shrink-0 text-blue-500" />
                      <div className="min-w-0">
                        <p className="truncate text-xs font-medium text-blue-700">联网搜索</p>
                        <p className="text-[11px] text-blue-400">已开启</p>
                      </div>
                      <button
                        type="button" title="关闭联网搜索"
                        onClick={() => setWebSearchEnabled(false)}
                        className="flex size-5 shrink-0 items-center justify-center rounded text-blue-400 transition hover:bg-blue-200 hover:text-blue-600"
                      >
                        <X className="size-3" />
                      </button>
                    </div>
                  )}
                  {/* 所有已选文档 pills */}
                  {activeDocs.filter(d => d.status === 'ready').map((doc) => (
                    <div key={doc.doc_id} className="flex max-w-[220px] shrink-0 items-center gap-2 rounded-md border border-zinc-200 bg-zinc-50 px-2 py-1.5">
                      <FileText className="size-4 shrink-0 text-zinc-600" />
                      <div className="min-w-0">
                        <p className="truncate text-xs font-medium text-zinc-800">{doc.title}</p>
                        <p className="truncate text-[11px] text-zinc-500">{doc.file_type.toUpperCase()} · {doc.chunk_count} chunks</p>
                      </div>
                      <button
                        type="button" title="移除文档"
                        onClick={() => removeActiveDocument(doc.doc_id)}
                        className="flex size-5 shrink-0 items-center justify-center rounded text-zinc-400 transition hover:bg-zinc-200 hover:text-zinc-800"
                      >
                        <X className="size-3" />
                      </button>
                    </div>
                  ))}
                  {uploads.slice(0, 5).map((item) => (
                    <AttachmentPill key={item.id} item={item} onRemove={removeUpload} />
                  ))}
                </div>
              ) : null}

              <textarea
                value={input}
                onChange={(event) => setInput(event.target.value)}
                onKeyDown={handleTextareaKeyDown}
                placeholder="今天帮你做些什么？"
                className="min-h-[92px] w-full resize-none border-0 bg-transparent px-2 py-2 text-sm leading-6 outline-none placeholder:text-zinc-400"
                rows={3}
              />

              {/* 底部操作栏：工具栏 + 发送 */}
              <div className="flex items-center justify-between gap-3 px-1 pt-2">
                <div className="flex min-w-0 items-center gap-2">
                  {/* 选择器 */}
                  <DepthSelector value={answerMode} onChange={setAnswerMode} disabled={isSending} />
                  <span className="text-zinc-200">|</span>
                  <ModelSelector value={modelType} onChange={setModelType} disabled={isSending} models={models} onConfigureCustom={() => setCustomModelOpen(true)} />
                  <span className="text-zinc-200">|</span>
                  <PermissionSelector value={permissionLevel} onChange={setPermissionLevel} disabled={isSending} />

                  {/* +号上传 */}
                  <div className="relative">
                    <button
                      type="button" title="添加材料" aria-expanded={uploadMenuOpen}
                      onClick={() => { setUploadMenuOpen((open) => { if (open) setShowRecentSubmenu(false); return !open }) }}
                      className="flex size-9 items-center justify-center rounded-md text-zinc-700 transition hover:bg-zinc-100"
                    >
                      <Plus className="size-5" />
                    </button>
                    {uploadMenuOpen ? (
                      <div
                        className="absolute bottom-11 left-0 z-20 flex rounded-xl border border-zinc-200 bg-white shadow-xl"
                        onMouseLeave={() => setShowRecentSubmenu(false)}
                      >
                        {/* 左侧菜单列 */}
                        <div className="w-56 shrink-0 p-2">
                          <p className="px-2 pb-1 pt-1 text-[11px] font-semibold uppercase text-zinc-400">添加材料</p>
                          <UploadMenuButton icon={FileText} label="文档" detail="PDF / Word / PPT" onClick={() => { documentInputRef.current?.click(); setUploadMenuOpen(false) }} />
                          <UploadMenuButton icon={FileImage} label="图片" detail="OCR 与视觉描述" onClick={() => { imageInputRef.current?.click(); setUploadMenuOpen(false) }} />
                          <UploadMenuButton icon={FileAudio} label="音频" detail="ASR 转写" onClick={() => { audioInputRef.current?.click(); setUploadMenuOpen(false) }} />
                          <UploadMenuButton icon={Video} label="视频" detail="记录并进入抽取流程" onClick={() => { videoInputRef.current?.click(); setUploadMenuOpen(false) }} />

                          {/* 近期文件 hover 触发 */}
                          <div
                            onMouseEnter={() => setShowRecentSubmenu(true)}
                          >
                            <button
                              type="button"
                              className="flex w-full items-center gap-3 rounded-md px-3 py-2 text-left text-sm text-zinc-700 transition hover:bg-zinc-100"
                            >
                              <FileText className="size-4 shrink-0 text-zinc-700" />
                              <span className="min-w-0 flex-1">
                                <span className="block text-sm font-medium text-zinc-900">近期文件</span>
                                <span className="block truncate text-xs text-zinc-500">
                                  {documents.filter(d => d.status === 'ready').length} 个可用
                                </span>
                              </span>
                              <ChevronRight className="size-4 shrink-0 text-zinc-400" />
                            </button>
                          </div>

                          {/* 网页搜索 - 点击开关 */}
                          <div>
                            <button
                              type="button"
                              onClick={() => { setWebSearchEnabled((v) => !v); setUploadMenuOpen(false) }}
                              className="flex w-full items-center gap-3 rounded-md px-3 py-2 text-left text-sm transition hover:bg-zinc-100"
                            >
                              <Globe className={`size-4 shrink-0 ${webSearchEnabled ? 'text-blue-500' : 'text-zinc-700'}`} />
                              <span className="min-w-0 flex-1">
                                <span className={`block text-sm font-medium ${webSearchEnabled ? 'text-blue-600' : 'text-zinc-900'}`}>网页搜索</span>
                                <span className="block truncate text-xs text-zinc-500">
                                  {webSearchEnabled ? '已开启' : '点击开启联网搜索'}
                                </span>
                              </span>
                              {webSearchEnabled && <CheckCircle2 className="size-3.5 shrink-0 text-blue-500" />}
                            </button>
                          </div>
                        </div>

                        {/* 右侧子面板 —— 与左侧菜单对齐 */}
                        {showRecentSubmenu && documents.filter(d => d.status === 'ready').length > 0 && (
                          <div className="w-72 border-l border-zinc-100 p-3">
                            <p className="mb-2 text-xs font-semibold text-zinc-500">从库中添加</p>
                            <div className="max-h-[260px] overflow-y-auto space-y-0.5">
                              {documents.filter(d => d.status === 'ready').slice(0, 8).map((doc) => (
                                <button
                                  key={doc.doc_id}
                                  type="button"
                                  onClick={() => {
                                    void addRecentDocument(doc)
                                  }}
                                  className={`flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm transition hover:bg-zinc-100 ${
                                    activeDocs.some(d => d.doc_id === doc.doc_id) ? 'bg-zinc-100' : ''
                                  }`}
                                >
                                  <FileText className="size-3.5 shrink-0 text-zinc-400" />
                                  <div className="min-w-0 flex-1">
                                    <p className="truncate text-sm text-zinc-700">{doc.title}</p>
                                    <p className="truncate text-[11px] text-zinc-400">
                                      {doc.file_type.toUpperCase()} · {doc.chunk_count} chunks
                                    </p>
                                  </div>
                                  {activeDocs.some(d => d.doc_id === doc.doc_id) && (
                                    <CheckCircle2 className="size-3.5 shrink-0 text-emerald-600" />
                                  )}
                                </button>
                              ))}
                            </div>
                          </div>
                        )}

                        {/* 无近期文件时的右侧占位提示 */}
                        {!showRecentSubmenu && documents.filter(d => d.status === 'ready').length === 0 && (
                          <div className="flex w-56 items-center justify-center border-l border-zinc-100 p-4">
                            <p className="text-center text-sm text-zinc-400">
                              暂无已处理文档
                              <br />
                              <span className="text-xs">上传后将在此显示</span>
                            </p>
                          </div>
                        )}
                      </div>
                    ) : null}
                  </div>
                </div>
                <button
                  type="submit" title={isSending && sendPhase ? sendPhase : '发送'}
                  disabled={!input.trim() || isSending}
                  className="flex size-11 shrink-0 items-center justify-center rounded-xl bg-zinc-950 text-white transition hover:bg-zinc-800 disabled:cursor-not-allowed disabled:bg-zinc-300"
                >
                  {isSending ? <Loader2 className="size-5 animate-spin" /> : <Send className="size-5" />}
                </button>
              </div>
            </div>
          </form>
        </main>
      </div>
      <CustomModelForm
        open={customModelOpen}
        onClose={() => setCustomModelOpen(false)}
        onSubmit={handleRegisterCustomModel}
      />
    </div>
  )
}

/* ════════════════════════════════════════════════
   子组件
   ════════════════════════════════════════════════ */

function EmptyWorkspace({ onPickPrompt }: { onPickPrompt: (prompt: string) => void }) {
  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-5">
      <div className="rounded-md border border-zinc-200 bg-white p-5">
        <div className="flex items-start gap-4">
          <div className="flex size-11 shrink-0 items-center justify-center rounded-md bg-emerald-600 text-white">
            <Bot className="size-6" />
          </div>
          <div className="min-w-0">
            <p className="text-lg font-semibold">VideoBrief 工作台</p>
            <p className="mt-1 text-sm text-zinc-500">直接输入问题即可开始对话，也可上传材料后提问</p>
          </div>
        </div>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {quickActions.map((action) => {
          const Icon = action.icon
          return (
            <button
              type="button" key={action.label}
              onClick={() => onPickPrompt(action.prompt)}
              className="flex min-h-20 items-center gap-3 rounded-md border border-zinc-200 bg-white p-4 text-left transition hover:border-zinc-300 hover:bg-zinc-50"
            >
              <div className="flex size-9 shrink-0 items-center justify-center rounded-md bg-zinc-100 text-zinc-700">
                <Icon className="size-5" />
              </div>
              <span className="text-sm font-medium text-zinc-800">{action.label}</span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

function UploadMenuButton({ icon: Icon, label, detail, onClick }: { icon: typeof FileText; label: string; detail: string; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} className="flex w-full items-center gap-3 rounded-md px-3 py-2 text-left transition hover:bg-zinc-100">
      <Icon className="size-4 shrink-0 text-zinc-700" />
      <span className="min-w-0">
        <span className="block text-sm font-medium text-zinc-900">{label}</span>
        <span className="block truncate text-xs text-zinc-500">{detail}</span>
      </span>
    </button>
  )
}

function AttachmentPill({ item, onRemove }: { item: UploadItem; onRemove: (id: string) => void }) {
  return (
    <div className="flex max-w-[220px] shrink-0 items-center gap-2 rounded-md border border-zinc-200 bg-zinc-50 px-2 py-1.5">
      <UploadFileIcon kind={item.kind} fileName={item.fileName} className="size-4 shrink-0 text-zinc-600" />
      <div className="min-w-0">
        <p className="truncate text-xs font-medium text-zinc-800">{item.fileName}</p>
        <p className="truncate text-[11px] text-zinc-500">{item.detail || item.status}</p>
        {typeof item.progress === 'number' && item.status !== 'ready' && item.status !== 'failed' ? (
          <span className="mt-1 block h-1 overflow-hidden rounded-full bg-zinc-200">
            <span className="block h-full rounded-full bg-blue-500 transition-all" style={{ width: `${Math.round(item.progress * 100)}%` }} />
          </span>
        ) : null}
      </div>
      <StatusDot status={item.status} />
      <button type="button" title="移除" onClick={() => onRemove(item.id)} className="flex size-5 shrink-0 items-center justify-center rounded text-zinc-400 transition hover:bg-zinc-200 hover:text-zinc-800">
        <X className="size-3" />
      </button>
    </div>
  )
}

function UploadFileIcon({ kind, fileName, className }: { kind: UploadItem['kind']; fileName: string; className: string }) {
  if (kind === 'document') return <FileText className={className} />
  if (isAudioFileName(fileName)) return <FileAudio className={className} />
  if (isVideoFileName(fileName)) return <Video className={className} />
  return <FileImage className={className} />
}

function routeReasonLabel(code: string): string {
  const labels: Record<string, string> = {
    'intent:simple': '简单问题',
    'intent:review': '审校/风险',
    'intent:technical': '技术分析',
    'context:long': '长上下文',
    'context:fits': '窗口匹配',
    'tools:preload': '工具结果',
    'tools:function_calling': '工具调用',
    'policy:balanced': '均衡策略',
    'policy:fast': '速度优先',
    'policy:cheap': '成本优先',
    'policy:quality': '质量优先',
    'output:brief': '简短预算',
    'output:standard': '标准预算',
    'output:detailed': '详细预算',
    'output:long_form': '长回答',
    'output_limit:unknown': '输出上限未知',
  }
  return labels[code] ?? code.replace(':', '：')
}

function generationNotice(message: Message): string | null {
  const generation = message.generation ?? message.traceSummary?.generation
  if (!generation) return null
  if (generation.truncated) return '回答达到输出上限，可能不完整'
  if (generation.length_recovered) return '回答曾被截断，已自动续写'
  return null
}

function MessageBubble({ message }: { message: Message }) {
  const user = message.role === 'user'
  const [traceOpen, setTraceOpen] = useState(false)
  const [approvals, setApprovals] = useState<PermissionApproval[]>(message.pendingApprovals ?? [])
  const [approvalBusy, setApprovalBusy] = useState<Record<string, boolean>>({})
  const [approvalResult, setApprovalResult] = useState<Record<string, string>>({})
  const summary = message.traceSummary

  const safeContent = typeof message.content === 'string' ? message.content : String(message.content ?? '')
  const hasTraces = !user && summary && typeof summary.tool_count === 'number' && summary.tool_count > 0
  const safeSteps: TraceSummaryStep[] = hasTraces && Array.isArray(summary!.steps) ? summary!.steps : []
  const safeLatencyMs = summary && typeof summary.latency_ms === 'number' ? summary.latency_ms : 0
  const safeSourceCount = summary && typeof summary.source_count === 'number' ? summary.source_count : 0
  const safeToolCount = summary && typeof summary.tool_count === 'number' ? summary.tool_count : 0
  const reasons = (message.modelRoute?.reason_codes ?? []).slice(0, 3).map(routeReasonLabel)
  const generation = message.generation ?? message.traceSummary?.generation
  const modelMetaVisible = !user && (message.modelUsed || reasons.length > 0 || message.modelFallback || generationNotice(message))
  const outputNotice = generationNotice(message)

  async function handleApproval(approval: PermissionApproval, action: 'approve' | 'deny') {
    setApprovalBusy((items) => ({ ...items, [approval.approval_id]: true }))
    try {
      const response = action === 'approve'
        ? await approvePermission(approval.approval_id)
        : await denyPermission(approval.approval_id, '用户在聊天界面拒绝')
      const nextStatus = response.approval.status
      setApprovals((items) => items.map((item) => (
        item.approval_id === approval.approval_id ? { ...item, status: nextStatus } : item
      )))
      if (action === 'approve' && response.result) {
        setApprovalResult((items) => ({
          ...items,
          [approval.approval_id]: response.result?.success ? '已批准并执行完成' : `执行失败：${response.result?.error ?? '未知错误'}`,
        }))
      } else {
        setApprovalResult((items) => ({ ...items, [approval.approval_id]: '已拒绝' }))
      }
    } catch (error) {
      setApprovalResult((items) => ({ ...items, [approval.approval_id]: errorMessage(error) }))
    } finally {
      setApprovalBusy((items) => ({ ...items, [approval.approval_id]: false }))
    }
  }

  return (
    <div className={`flex ${user ? 'justify-end' : 'justify-start'}`}>
      <div className="min-w-0 max-w-[78%]">
        {/* 思考过程 — 在回答框之外，灰色内联展示 */}
        {!user && (
          <ThinkingPanel
            content={message.reasoningContent}
            streaming={message.isStreaming}
            durationMs={message.thinkingDurationMs}
          />
        )}

        <div className={`overflow-hidden rounded-md px-4 py-3 text-sm leading-6 break-words ${user ? 'bg-zinc-950 text-white' : message.isStreaming ? 'text-zinc-800' : 'border border-zinc-200 bg-white text-zinc-800'}`}>
          {user ? (
            <span className="whitespace-pre-wrap">{safeContent}</span>
          ) : (
            <div className="assistant-markdown">
              <ReactMarkdown remarkPlugins={[remarkGfm]}>{safeContent}</ReactMarkdown>
            </div>
          )}
        </div>

        {message.generatedFile && message.generatedFile.filename && (
          <DownloadCard file={message.generatedFile} />
        )}

        {!user && message.sources?.some((source) => source.modality === 'video') ? (
          <div className="mt-2 rounded-md border border-zinc-200 bg-white p-2.5">
            <p className="mb-1.5 text-[11px] font-semibold text-zinc-600">视频证据</p>
            <div className="flex flex-wrap gap-1.5">
              {message.sources.filter((source) => source.modality === 'video').slice(0, 6).map((source, index) => (
                <span key={`${source.media_id ?? 'video'}-${source.timecode ?? source.chunk ?? index}`} className="rounded bg-blue-50 px-2 py-1 text-[11px] text-blue-700">
                  {source.filename || '视频'}{source.timecode && source.timecode !== 'layered' ? ` · ${source.timecode}` : ''}
                </span>
              ))}
            </div>
          </div>
        ) : null}

        {modelMetaVisible && (
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-500">
            {message.modelUsed && (
              <span className="rounded bg-zinc-100 px-1.5 py-0.5 font-medium text-zinc-700">
                {message.modelAuto ? 'Auto' : 'Model'}: {message.modelUsed}
              </span>
            )}
            {message.modelFallback && (
              <span className="rounded bg-amber-50 px-1.5 py-0.5 font-medium text-amber-700">
                已降级{message.modelFallbackFrom ? `：${message.modelFallbackFrom}` : ''}
              </span>
            )}
            {reasons.map((reason) => (
              <span key={reason} className="rounded bg-blue-50 px-1.5 py-0.5 text-blue-700">{reason}</span>
            ))}
            {outputNotice && (
              <span className={`rounded px-1.5 py-0.5 font-medium ${generation?.truncated ? 'bg-red-50 text-red-700' : 'bg-emerald-50 text-emerald-700'}`}>
                {outputNotice}
              </span>
            )}
          </div>
        )}

        {hasTraces && (
          <div className="mt-1.5">
            <button type="button" onClick={() => setTraceOpen((v) => !v)} className="flex items-center gap-1.5 rounded px-1.5 py-0.5 text-xs text-zinc-400 transition hover:bg-zinc-100 hover:text-zinc-600">
              <span>已检索 {safeSourceCount} 个片段 · 调用 {safeToolCount} 个工具 · 耗时 {(safeLatencyMs / 1000).toFixed(1)}s</span>
              <ChevronRight className={`size-3 transition ${traceOpen ? 'rotate-90' : ''}`} />
            </button>
            {traceOpen && safeSteps.length > 0 && (
              <div className="mt-2 rounded-md border border-zinc-200 bg-zinc-50 p-3 text-xs">
                <p className="mb-2 font-semibold text-zinc-700">执行记录</p>
                <ol className="space-y-2">
                  {safeSteps.map((step, i) => (
                    <li key={i} className="flex gap-2">
                      <span className="mt-0.5 shrink-0 font-mono text-zinc-400">{i + 1}.</span>
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <code className="rounded bg-zinc-200 px-1 py-0.5 text-[11px] font-medium text-zinc-800">{step.tool_name ?? 'unknown'}</code>
                          {step.status === 'success' ? <CheckCircle2 className="size-3 text-emerald-600" /> : <AlertCircle className="size-3 text-red-500" />}
                          {step.cached && <span className="rounded bg-amber-100 px-1 text-[10px] text-amber-700">缓存</span>}
                        </div>
                        <p className="mt-0.5 text-zinc-500">参数：{step.params_summary || '—'}</p>
                        <p className="text-zinc-500">结果：{step.result_summary ?? '—'}</p>
                      </div>
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </div>
        )}

        {!user && approvals.length > 0 && (
          <div className="mt-2 space-y-2">
            {approvals.map((approval) => {
              const pending = approval.status === 'pending'
              const busy = Boolean(approvalBusy[approval.approval_id])
              return (
                <div key={approval.approval_id} className="rounded-md border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0">
                      <p className="font-medium">需要审批：{approval.tool_name}</p>
                      <p className="mt-0.5 text-amber-700">{approval.approval_message}</p>
                    </div>
                    {pending ? (
                      <div className="flex shrink-0 items-center gap-1.5">
                        <button type="button" disabled={busy} onClick={() => handleApproval(approval, 'approve')} className="inline-flex items-center gap-1 rounded bg-amber-900 px-2 py-1 font-medium text-white transition hover:bg-amber-800 disabled:opacity-50">
                          <CheckCircle2 className="size-3" />
                          允许
                        </button>
                        <button type="button" disabled={busy} onClick={() => handleApproval(approval, 'deny')} className="inline-flex items-center gap-1 rounded border border-amber-300 px-2 py-1 font-medium text-amber-900 transition hover:bg-amber-100 disabled:opacity-50">
                          <X className="size-3" />
                          拒绝
                        </button>
                      </div>
                    ) : (
                      <span className="rounded bg-white px-2 py-1 font-medium text-amber-800">{approval.status}</span>
                    )}
                  </div>
                  {approvalResult[approval.approval_id] && (
                    <p className="mt-2 text-amber-700">{approvalResult[approval.approval_id]}</p>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}

function SafeMessageBubble({ message }: { message: Message }) {
  return (
    <ErrorBoundary
      fallback={
        <div className="flex justify-start">
          <div className="min-w-0 max-w-[78%] rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            该消息渲染失败，已跳过。
          </div>
        </div>
      }
    >
      <MessageBubble message={message} />
    </ErrorBoundary>
  )
}

function StatusDot({ status }: { status: string }) {
  const clean = status.toLowerCase()
  const className =
    clean === 'ready' || clean === 'success' || clean === 'skipped' ? 'bg-emerald-500'
    : clean === 'failed' ? 'bg-red-500'
    : clean === 'unavailable' ? 'bg-amber-500'
    : 'bg-blue-500'
  return <span className={`mt-1 size-2.5 shrink-0 rounded-full ${className}`} />
}

/* ──── 工具函数 ──── */

function isVideoUploadResponse(response: MediaUploadResponse): response is Extract<MediaUploadResponse, { task_id: string }> {
  return 'task_id' in response
}

function mediaUploadPatch(response: MediaExtractionResponse): Partial<UploadItem> {
  const status = response.extraction.status
  return {
    status,
    detail: response.rag_indexed ? `${response.indexed_chunks} chunks indexed`
      : response.extraction.error || response.extraction.provider,
    ragIndexed: response.rag_indexed,
    mediaId: response.media_id,
    extractionId: response.extraction_id,
  }
}

function mediaStageLabel(stage: string): string {
  const labels: Record<string, string> = {
    queued: '等待处理',
    probing: '读取视频信息',
    multimodal: 'ASR 与关键帧 OCR 并行处理',
    asr: '语音识别',
    frames: '关键帧 OCR',
    merging: '合并多模态时间线',
    indexing: '写入向量索引',
    analyzing: 'Agent 分析',
    evaluating: '结果校验',
    completed: '处理完成',
    failed: '处理失败',
    cancelled: '已取消',
  }
  return labels[stage] ?? stage
}

function documentTaskFailureDetail(task: DocumentTask): string {
  const stage = task.failed_stage ? `阶段 ${task.failed_stage}` : '文档入库'
  return task.error_message ? `${stage}: ${task.error_message}` : `${stage}失败，请查看后端任务日志。`
}

function extensionOf(fileName: string): string {
  return fileName.includes('.') ? fileName.split('.').pop()?.toLowerCase() ?? '' : ''
}

function isDocumentFile(file: File): boolean {
  return supportedDocumentExtensions.includes(extensionOf(file.name))
}

function isMediaFile(file: File): boolean {
  return file.type.startsWith('image/') || file.type.startsWith('audio/') || file.type.startsWith('video/') || supportedMediaExtensions.includes(extensionOf(file.name))
}

function isVideoFile(file: File): boolean {
  return file.type.startsWith('video/') || isVideoFileName(file.name)
}

function isAudioFileName(fileName: string): boolean {
  return ['mp3', 'wav', 'm4a', 'aac', 'ogg', 'flac'].includes(extensionOf(fileName))
}

function isVideoFileName(fileName: string): boolean {
  return ['mp4', 'mov', 'avi', 'mkv', 'webm', 'm4v'].includes(extensionOf(fileName))
}

function shortId(value: string): string {
  return value.length > 10 ? `${value.slice(0, 8)}...` : value
}

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 503) return '服务未就绪，请等待后端启动完成'
    if (error.status === 500) return '服务器内部错误，请检查后端日志'
    if (error.status === 0 || !error.status) return '无法连接到后端服务，请检查后端是否运行'
    return error.message
  }
  if (error instanceof TypeError && error.message === 'Failed to fetch') {
    return '无法连接到后端服务，请检查后端是否运行、端口配置（VITE_DOCFLOW_API_BASE_URL）是否正确'
  }
  if (error instanceof Error) return error.message
  return String(error ?? '')
}

export default App
