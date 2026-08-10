export type DocumentStatus = 'queued' | 'processing' | 'ready' | 'failed'
export type MediaStatus = 'success' | 'skipped' | 'unavailable' | 'failed'

export interface Document {
  doc_id: string
  title: string
  original_filename: string
  file_type: string
  status: DocumentStatus
  chunk_count: number
  user_id?: string
  tenant_id?: string
  conv_id?: string
  failed_stage?: string | null
  error_message?: string | null
  created_at: string
  updated_at: string
}

export interface DocumentTask {
  id: string
  doc_id: string
  task_type: string
  status: string
  progress: number
  attempts: number
  result_json?: string | null
  failed_stage?: string | null
  error_message?: string | null
  created_at: string
  updated_at: string
}

export interface DocumentUploadResponse {
  doc_id: string
  task_id: string
  status: DocumentStatus
  title: string
  file_type: string
}

export interface MediaAsset {
  media_id: string
  filename: string
  content_type: string
  modality: string
  size_bytes: number
  digest?: string
  storage_path?: string
  object_uri?: string
  doc_id?: string | null
  user_id: string
  tenant_id?: string
  conv_id?: string
  created_at?: string
  latest_task?: MediaTask | null
  latest_extraction?: MediaExtraction | null
}

export type MediaTaskStatus = 'queued' | 'processing' | 'retrying' | 'completed' | 'failed' | 'cancelled'

export interface MediaTask {
  task_id: string
  media_id: string
  task_type: string
  status: MediaTaskStatus
  stage: string
  progress: number
  attempt_count: number
  max_attempts: number
  checkpoint?: Record<string, unknown>
  result_extraction_id?: string | null
  error?: string
  created_at: string
  updated_at: string
}

export interface MediaExtraction {
  modality?: string
  pipeline: string
  provider: string
  model?: string
  status: MediaStatus
  text?: string
  confidence?: number | null
  metadata?: Record<string, unknown>
  error?: string
}

export interface MediaExtractionResponse {
  media_id: string
  extraction_id: string
  block: {
    modality: string
    status: string
    filename: string
    content_type: string
    size_bytes: number
    metadata?: Record<string, unknown>
  }
  extraction: MediaExtraction
  context: string
  rag_indexed: boolean
  indexed_chunks: number
  rag_indexing_error?: string
}

export interface VideoUploadResponse {
  media_id: string
  task_id: string
  status: MediaTaskStatus
  stage: string
  progress: number
  modality: 'video'
  deduplicated: boolean
  media: MediaAsset
}

export type MediaUploadResponse = MediaExtractionResponse | VideoUploadResponse

export interface VideoTimelineSegment {
  segment_id?: string
  segment_index?: number
  start_ms: number
  end_ms: number
  transcript: string
  ocr_texts: string[]
  captions: string[]
  frame_refs: string[]
  evidence: Array<Record<string, unknown>>
}

export interface VideoContextResponse {
  media_id: string
  video_context: {
    context_id: string
    media_id: string
    pipeline_version: string
    duration_ms: number
    summary: string
    context: Record<string, unknown>
    created_at: string
  }
  segments: VideoTimelineSegment[]
}

export interface SourceItem {
  source_type?: string
  doc_id?: string
  chunk?: number | string
  score?: number | string
  media_id?: string
  extraction_id?: string
  tool_name?: string
  trace_id?: string
  title?: string
  content_preview?: string
  user_id?: string
  modality?: string
  pipeline?: string
  provider?: string
  model?: string
  filename?: string
  start_ms?: number
  end_ms?: number
  timecode?: string
  context_layer?: string
  segment_index?: number
}

export interface ToolTrace {
  id: string
  request_id: string
  user_id: string
  conv_id: string
  doc_id?: string | null
  step_index: number
  tool_name: string
  params: Record<string, unknown>
  success: boolean
  observation: string
  error?: string | null
  latency_ms?: number
  cached?: boolean
  reranked?: boolean
  reasoning_content?: string
  result_data?: unknown
}

export interface TraceSummaryStep {
  tool_name: string
  status: string
  params_summary: string
  result_summary: string
  cached: boolean
}

export interface TraceSummary {
  tool_count: number
  source_count: number
  latency_ms: number
  steps: TraceSummaryStep[]
  generation?: GenerationTrace | null
}

export interface GenerationTrace {
  finish_reason?: string | null
  output_tokens?: number | null
  requested_max_tokens?: number | null
  effective_max_tokens?: number | null
  length_recovery_attempts?: number
  length_recovered?: boolean
  truncated?: boolean
}

export interface ChatResponse {
  conv_id: string
  doc_id?: string | null
  response: string
  agent_type: string
  latency_ms: number
  sources: SourceItem[]
  tool_traces: ToolTrace[]
  trace_summary?: TraceSummary
  model_used?: string | null
  model_auto?: boolean | null
  model_fallback?: boolean
  model_route?: {
    model_name?: string
    fallback_chain?: string[]
    reason_codes?: string[]
    policy?: string
    estimated_prompt_tokens?: number
    estimated_output_tokens?: number
    estimated_cost?: number
    cost_basis?: string
    confidence?: number
  } | null
  model_fallback_from?: string | null
  model_fallback_reason?: string | null
  generation?: GenerationTrace | null
  reasoning_content?: string | null
  generated_file?: {
    filename: string
    format: string
    size: number
    download_url: string
    mime_type: string
  } | null
  status?: string | null
  run_id?: string | null
  gate_ids?: string[]
  checkpoint_version?: number | null
  video_evidence_validation?: {
    applies: boolean
    valid: boolean
    citation_count: number
    valid_citation_count: number
    invalid_citations: string[]
    grounding_score: number
  } | null
}

export type ChatStreamEvent = {
  type: string
  delta?: string
  content?: string
  conv_id?: string
  intent?: string
  agent_type?: string
  escalated?: boolean
  latency_ms?: number
  knowledge_used?: boolean
  reasoning_content?: string | null
  trace_summary?: TraceSummary
  message?: string
  request_id?: string
  status?: string
  run_id?: string
  gate_ids?: string[]
  checkpoint_version?: number
  video_evidence_validation?: ChatResponse['video_evidence_validation']
  generated_file?: ChatResponse['generated_file']
  sources?: SourceItem[]
}

export interface PermissionApproval {
  approval_id: string
  tool_name: string
  params: Record<string, unknown>
  context: Record<string, unknown>
  request_id: string
  user_id: string
  conv_id: string
  approval_message: string
  status: string
  denied_reason?: string
  created_at: string
  expires_at: string
}

export interface PermissionActionResponse {
  approval: PermissionApproval
  result?: {
    success: boolean
    tool_name: string
    data?: unknown
    error?: string | null
    latency_ms?: number
  } | null
}

export type HumanDecision = 'approve' | 'reject' | 'modify' | 'replan' | 'cancel'

export interface HumanGate {
  gate_id: string
  run_id: string
  execution_id: string
  task_id?: string | null
  gate_type: string
  status: string
  checkpoint_version: number
  tool_call_id?: string | null
  tool_name?: string | null
  public_payload: Record<string, unknown>
  risk_snapshot: Record<string, unknown>
  allowed_decisions: HumanDecision[]
  allowed_resolution_codes: string[]
  reviewer_policy?: { roles?: string[]; separation_of_duty?: boolean }
  review_stage: number
  review_stage_count: number
  decision_type?: HumanDecision | null
  resolution_code?: string | null
  reason_code?: string | null
  reason_text?: string | null
  decided_by?: string | null
  decided_at?: string | null
  expires_at: string
  created_at: string
  updated_at: string
}

export interface AgentRun {
  run_id: string
  request_id: string
  task_id?: string | null
  status: string
  run_version: number
  lease_epoch: number
  pending_gates: string[]
  result?: unknown
  result_ref?: string | null
  error?: string | null
  created_at: string
  updated_at: string
  completed_at?: string | null
}

export interface EvidenceBoardWorkItem {
  work_item_id: string
  status: string
  goal?: string
  required_capabilities?: string[]
  owner_agent_id?: string | null
  owner_agent_version?: string | null
  attempt: number
  max_attempts: number
  lease_expires_at?: string | null
  wait_reason?: string | null
  version: number
}

export interface EvidenceBoardArtifact {
  artifact_id: string
  artifact_type: string
  artifact_version: number
  owner_agent_id: string
  review_state: string
  adoption_state: string
  content_hash: string
  evidence_refs?: Array<{ evidence_id: string }>
}

export interface EvidenceBoardReview {
  review_id: string
  artifact_id: string
  reviewer_id: string
  decision: string
  created_at: string
}

export interface EvidenceBoardSnapshot {
  run: AgentRun
  goal?: { goal?: string; completion_criteria?: string[] }
  work_items: EvidenceBoardWorkItem[]
  artifacts: EvidenceBoardArtifact[]
  reviews: EvidenceBoardReview[]
  progress?: {
    ledger_version?: number
    progress?: {
      reason_summary?: string
      next_action?: string
    }
  } | null
  event_cursor: number
  snapshot_hash: string
}

export interface AgentTask {
  task_id: string
  title: string
  description: string
  status: string
  agent_id: string
  conv_id: string
  created_at: number
  started_at: number | null
  finished_at: number | null
  error: string
  retry_count: number
  max_retries: number
  priority: number
  run_id?: string | null
}

export type TaskStats = Record<string, number>

export interface SkillMetadata {
  name: string
  display_name?: string
  description: string
  when_to_use?: string
  allowed_tools?: string[]
  allowed_agents?: string[]
  paths?: string[]
  category?: string
  tags?: string[]
  user_invocable?: boolean
  is_builtin?: boolean  // Phase 0: 区分内置/自定义
  enabled?: boolean     // Phase 1: 从 API 获取启用状态
}

const configuredApiBaseUrl = import.meta.env.VITE_DOCFLOW_API_BASE_URL
const API_BASE_URL = (configuredApiBaseUrl ?? '').replace(/\/+$/, '')

export interface ModelInfo {
  name: string
  provider: string
  cost_ratio: number
  capabilities: string[]
  max_tokens: number
  context_window?: number
  max_output_tokens?: number | null
  tags: string[]
}

export interface ModelsResponse {
  models: ModelInfo[]
  default: string | null
}

export class ApiError extends Error {
  status: number
  detail: unknown

  constructor(message: string, status: number, detail?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

export function getApiBaseUrl(): string {
  return API_BASE_URL
}

export function normalizeDocumentStatus(status: string): DocumentStatus {
  const clean = status.toLowerCase().trim()
  if (clean === 'queued' || clean === 'ready' || clean === 'failed') {
    return clean
  }
  if (clean === 'uploaded') {
    return 'queued'
  }
  return 'processing'
}

export function normalizeTaskStatus(task: DocumentTask): DocumentStatus {
  const clean = task.status.toLowerCase().trim()
  if (clean === 'success') {
    return 'ready'
  }
  if (clean === 'failed') {
    return 'failed'
  }
  if (clean === 'queued') {
    return 'queued'
  }
  return 'processing'
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const controller = new AbortController()
  const timeoutMs = path.startsWith('/documents/upload') ? 60000
    : path.startsWith('/documents/chat') || path.startsWith('/chat') ? 120000
    : 20000
  const timer = setTimeout(() => controller.abort(), timeoutMs)

  try {
    const fetchInit: RequestInit = { ...init }
    // Only attach signal if no custom signal already provided
    if (!fetchInit.signal) {
      fetchInit.signal = controller.signal
    }
    const response = await fetch(`${API_BASE_URL}${path}`, fetchInit)
    const contentType = response.headers.get('content-type') ?? ''
    const payload = contentType.includes('application/json') ? await response.json() : await response.text()

    if (!contentType.includes('application/json')) {
      throw new ApiError('API did not return JSON. Set VITE_DOCFLOW_API_BASE_URL if the backend is on another origin.', response.status, payload)
    }

    if (!response.ok) {
      const detail = typeof payload === 'object' && payload !== null && 'detail' in payload ? payload.detail : payload
      throw new ApiError(String(detail || response.statusText), response.status, detail)
    }

    return payload as T
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new ApiError('请求超时，请检查网络连接后重试', 408)
    }
    throw error
  } finally {
    clearTimeout(timer)
  }
}

export async function listDocuments(args: { scope?: 'session' | 'user' | 'legacy'; convId?: string } = {}): Promise<Document[]> {
  const params = new URLSearchParams()
  if (args.scope) params.set('scope', args.scope)
  if (args.convId) params.set('conv_id', args.convId)
  const query = params.toString()
  const payload = await requestJson<{ documents: Document[] }>(`/documents${query ? `?${query}` : ''}`)
  return (payload.documents ?? []).map((doc) => ({
    ...doc,
    status: normalizeDocumentStatus(doc.status),
  }))
}

export async function getDocument(docId: string, args: { convId?: string } = {}): Promise<Document> {
  const params = new URLSearchParams()
  if (args.convId) params.set('conv_id', args.convId)
  const query = params.toString()
  const payload = await requestJson<{ document: Document & { id?: string } }>(
    `/documents/${encodeURIComponent(docId)}${query ? `?${query}` : ''}`,
  )
  const raw = payload.document
  return {
    ...raw,
    doc_id: raw.doc_id ?? raw.id ?? docId,
    status: normalizeDocumentStatus(raw.status),
  }
}

export async function uploadDocument(file: File, args: { convId: string }): Promise<DocumentUploadResponse> {
  const form = new FormData()
  form.append('file', file)
  form.append('conv_id', args.convId)
  const title = file.name.replace(/\.[^.]+$/, '')
  const query = title ? `?title=${encodeURIComponent(title)}` : ''
  const payload = await requestJson<DocumentUploadResponse>(`/documents/upload${query}`, {
    method: 'POST',
    body: form,
  })
  return {
    ...payload,
    status: normalizeDocumentStatus(payload.status),
  }
}

export async function getDocumentTask(taskId: string, args: { convId?: string } = {}): Promise<DocumentTask> {
  const params = new URLSearchParams()
  if (args.convId) params.set('conv_id', args.convId)
  const query = params.toString()
  return requestJson<DocumentTask>(`/documents/tasks/${encodeURIComponent(taskId)}${query ? `?${query}` : ''}`)
}

export async function attachDocumentToConversation(docId: string, convId: string): Promise<Document> {
  const payload = await requestJson<{ document: Document & { id?: string } }>(
    `/documents/${encodeURIComponent(docId)}/attach`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conv_id: convId }),
    },
  )
  const raw = payload.document
  return {
    ...raw,
    doc_id: raw.doc_id ?? raw.id ?? docId,
    status: normalizeDocumentStatus(raw.status),
  }
}

export async function uploadMedia(
  file: File,
  args: { docId?: string; convId: string; userId?: string },
): Promise<MediaUploadResponse> {
  const form = new FormData()
  form.append('file', file)
  if (args.docId) {
    form.append('doc_id', args.docId)
  }
  form.append('conv_id', args.convId)
  form.append('user_id', args.userId ?? 'web-user')
  return requestJson<MediaUploadResponse>('/multimodal/extract', {
    method: 'POST',
    body: form,
  })
}

export async function listMedia(args: { convId?: string; modality?: string } = {}): Promise<MediaAsset[]> {
  const params = new URLSearchParams()
  if (args.convId) params.set('conv_id', args.convId)
  if (args.modality) params.set('modality', args.modality)
  const query = params.toString()
  const payload = await requestJson<{ media: MediaAsset[] }>(`/media${query ? `?${query}` : ''}`)
  return payload.media ?? []
}

export async function getMediaTask(taskId: string, args: { convId?: string } = {}): Promise<MediaTask> {
  const params = new URLSearchParams()
  if (args.convId) params.set('conv_id', args.convId)
  const query = params.toString()
  const payload = await requestJson<{ task: MediaTask }>(
    `/media/tasks/${encodeURIComponent(taskId)}${query ? `?${query}` : ''}`,
  )
  return payload.task
}

export async function retryMediaTask(taskId: string, args: { convId?: string } = {}): Promise<MediaTask> {
  const params = new URLSearchParams()
  if (args.convId) params.set('conv_id', args.convId)
  const query = params.toString()
  const payload = await requestJson<{ task: MediaTask }>(
    `/media/tasks/${encodeURIComponent(taskId)}/retry${query ? `?${query}` : ''}`,
    { method: 'POST' },
  )
  return payload.task
}

export async function getVideoContext(mediaId: string, args: { convId?: string } = {}): Promise<VideoContextResponse> {
  const params = new URLSearchParams()
  if (args.convId) params.set('conv_id', args.convId)
  const query = params.toString()
  return requestJson<VideoContextResponse>(
    `/media/${encodeURIComponent(mediaId)}/context${query ? `?${query}` : ''}`,
  )
}

export async function deleteMedia(mediaId: string, args: { convId?: string } = {}): Promise<void> {
  const params = new URLSearchParams()
  if (args.convId) params.set('conv_id', args.convId)
  const query = params.toString()
  await requestJson(`/media/${encodeURIComponent(mediaId)}${query ? `?${query}` : ''}`, {
    method: 'DELETE',
  })
}

export function mediaContentUrl(mediaId: string, args: { convId?: string } = {}): string {
  const params = new URLSearchParams()
  if (args.convId) params.set('conv_id', args.convId)
  const query = params.toString()
  return `${API_BASE_URL}/media/${encodeURIComponent(mediaId)}/content${query ? `?${query}` : ''}`
}

export async function chatWithDocument(args: {
  message: string
  docId?: string
  convId?: string
  userId?: string
  topK?: number
  answerMode?: string
  modelType?: string
  autoPolicy?: string
  permissionLevel?: string
  webSearchEnabled?: boolean
}): Promise<ChatResponse> {
  return requestJson<ChatResponse>('/documents/chat', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      message: args.message,
      user_id: args.userId ?? 'web-user',
      conv_id: args.convId,
      doc_id: args.docId,
      top_k: args.topK ?? 4,
      answer_mode: args.answerMode ?? 'standard',
      model: args.modelType === 'auto' || !args.modelType ? null : args.modelType,
      auto_mode: args.modelType === 'auto' || !args.modelType,
      auto_policy: args.autoPolicy ?? null,
      permission_level: args.permissionLevel ?? 'default',
      web_search_enabled: args.webSearchEnabled ?? false,
    }),
  })
}

export async function streamChatWithDocument(
  args: {
    message: string
    docId: string
    convId?: string
    userId?: string
    topK?: number
    answerMode?: string
    modelType?: string
    autoPolicy?: string
    permissionLevel?: string
    webSearchEnabled?: boolean
  },
  onEvent: (event: ChatStreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const form = new FormData()
  form.append('message', args.message)
  form.append('user_id', args.userId ?? 'web-user')
  form.append('conv_id', args.convId ?? crypto.randomUUID())
  form.append('doc_id', args.docId)
  form.append('top_k', String(args.topK ?? 4))
  form.append('answer_mode', args.answerMode ?? 'standard')
  form.append('permission_level', args.permissionLevel ?? 'default')
  form.append('web_search_enabled', args.webSearchEnabled ? 'true' : 'false')
  if (args.modelType && args.modelType !== 'auto') {
    form.append('model', args.modelType)
    form.append('auto_mode', 'false')
  } else {
    form.append('auto_mode', 'true')
  }
  if (args.autoPolicy) form.append('auto_policy', args.autoPolicy)

  const response = await fetch(`${API_BASE_URL}/documents/chat/stream`, {
    method: 'POST',
    body: form,
    signal,
  })

  await consumeSseResponse(response, onEvent)
}

export async function streamChat(
  args: {
    message: string
    convId?: string
    userId?: string
    useRouter?: boolean
    modelType?: string
    autoPolicy?: string
    permissionLevel?: string
    webSearchEnabled?: boolean
  },
  onEvent: (event: ChatStreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const form = new FormData()
  form.append('message', args.message)
  form.append('user_id', args.userId ?? 'web-user')
  form.append('conv_id', args.convId ?? crypto.randomUUID())
  form.append('use_router', args.useRouter ? 'true' : 'false')
  form.append('permission_level', args.permissionLevel ?? 'default')
  form.append('web_search_enabled', args.webSearchEnabled ? 'true' : 'false')
  if (args.modelType && args.modelType !== 'auto') {
    form.append('model', args.modelType)
    form.append('auto_mode', 'false')
  } else {
    form.append('auto_mode', 'true')
  }
  if (args.autoPolicy) form.append('auto_policy', args.autoPolicy)

  const response = await fetch(`${API_BASE_URL}/chat/stream`, {
    method: 'POST',
    body: form,
    signal,
  })

  await consumeSseResponse(response, onEvent)
}

async function consumeSseResponse(
  response: Response,
  onEvent: (event: ChatStreamEvent) => void,
): Promise<void> {
  if (!response.ok || !response.body) {
    const detail = await response.text()
    throw new ApiError(detail || response.statusText, response.status, detail)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })

      let separator = findSseSeparator(buffer)
      while (separator) {
        const rawEvent = buffer.slice(0, separator.index)
        buffer = buffer.slice(separator.index + separator.length)
        const parsed = parseSseEvent(rawEvent)
        if (parsed) {
          onEvent(parsed)
        }
        separator = findSseSeparator(buffer)
      }
    }

    buffer += decoder.decode()
    const parsed = parseSseEvent(buffer.trim())
    if (parsed) {
      onEvent(parsed)
    }
  } finally {
    reader.releaseLock()
  }
}

function findSseSeparator(buffer: string): { index: number; length: number } | null {
  const match = /\r?\n\r?\n/.exec(buffer)
  return match ? { index: match.index, length: match[0].length } : null
}

function parseSseEvent(rawEvent: string): ChatStreamEvent | null {
  if (!rawEvent.trim()) return null
  let type = 'message'
  const dataLines: string[] = []
  for (const line of rawEvent.split(/\r?\n/)) {
    if (line.startsWith('event:')) {
      type = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trimStart())
    }
  }
  const dataText = dataLines.join('\n')
  const payload = dataText ? JSON.parse(dataText) : {}
  return { type, ...(payload && typeof payload === 'object' ? payload : { data: payload }) }
}

export async function listModels(): Promise<ModelsResponse> {
  return requestJson<ModelsResponse>('/models')
}

export async function listSkills(args: {
  source?: 'tools' | 'registry' | 'merged'
  agentType?: string
  docId?: string
  fileType?: string
} = {}): Promise<SkillMetadata[]> {
  const params = new URLSearchParams()
  params.set('source', args.source ?? 'registry')
  if (args.agentType) params.set('agent_type', args.agentType)
  if (args.docId) params.set('doc_id', args.docId)
  if (args.fileType) params.set('file_type', args.fileType)
  const payload = await requestJson<{ skills: SkillMetadata[] }>(`/skills?${params.toString()}`)
  return payload.skills ?? []
}

export interface CustomModelInput {
  name: string
  provider: string
  api_key: string
  base_url: string
  model_id: string
  context_window: number
  max_output_tokens?: number | null
  capabilities: string[]
}

export async function registerCustomModel(model: CustomModelInput): Promise<{ model: ModelInfo }> {
  return requestJson<{ model: ModelInfo }>('/models/custom', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(model),
  })
}

export async function approvePermission(approvalId: string): Promise<PermissionActionResponse> {
  return requestJson<PermissionActionResponse>(`/permissions/${encodeURIComponent(approvalId)}/approve`, {
    method: 'POST',
  })
}

export async function denyPermission(approvalId: string, reason = ''): Promise<PermissionActionResponse> {
  return requestJson<PermissionActionResponse>(`/permissions/${encodeURIComponent(approvalId)}/deny`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ reason }),
  })
}

export async function listHumanGates(args: {
  status?: string
  runId?: string
  taskId?: string
  limit?: number
} = {}): Promise<HumanGate[]> {
  const params = new URLSearchParams()
  params.set('status', args.status ?? 'pending')
  if (args.runId) params.set('run_id', args.runId)
  if (args.taskId) params.set('task_id', args.taskId)
  params.set('limit', String(args.limit ?? 100))
  const payload = await requestJson<{ items: HumanGate[] }>(`/human-gates?${params.toString()}`)
  return payload.items ?? []
}

export async function getHumanGate(gateId: string): Promise<HumanGate> {
  return requestJson<HumanGate>(`/human-gates/${encodeURIComponent(gateId)}`)
}

export async function decideHumanGate(args: {
  gate: HumanGate
  decision: HumanDecision
  decisionId?: string
  reasonCode?: string
  reasonText?: string
  resolutionCode?: string
  editedPayload?: Record<string, unknown>
}): Promise<{ gate: HumanGate; resume_status: string }> {
  return requestJson<{ gate: HumanGate; resume_status: string }>(
    `/human-gates/${encodeURIComponent(args.gate.gate_id)}/decide`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        expected_checkpoint_version: args.gate.checkpoint_version,
        decision_id: args.decisionId ?? crypto.randomUUID(),
        decision: args.decision,
        reason_code: args.reasonCode ?? '',
        reason_text: args.reasonText ?? '',
        resolution_code: args.resolutionCode ?? '',
        edited_payload: args.editedPayload,
      }),
    },
  )
}

export async function getAgentRun(runId: string): Promise<AgentRun> {
  return requestJson<AgentRun>(`/agent-runs/${encodeURIComponent(runId)}`)
}

export async function getEvidenceBoard(runId: string): Promise<EvidenceBoardSnapshot> {
  return requestJson<EvidenceBoardSnapshot>(`/agent-runs/${encodeURIComponent(runId)}/board`)
}

export async function cancelEvidenceBoardRun(board: EvidenceBoardSnapshot): Promise<AgentRun> {
  return requestJson<AgentRun>(`/agent-runs/${encodeURIComponent(board.run.run_id)}/control`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      command: 'cancel',
      expected_run_version: board.run.run_version,
      reason: 'user_cancel',
    }),
  })
}

async function controlAgentRun(
  run: AgentRun,
  command: 'pause' | 'resume' | 'cancel',
  reasonCode = '',
): Promise<Pick<AgentRun, 'run_id' | 'status' | 'run_version'>> {
  return requestJson<Pick<AgentRun, 'run_id' | 'status' | 'run_version'>>(
    `/agent-runs/${encodeURIComponent(run.run_id)}/${command}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        control_request_id: crypto.randomUUID(),
        expected_run_version: run.run_version,
        reason_code: reasonCode,
      }),
    },
  )
}

export async function pauseAgentRun(run: AgentRun) {
  return controlAgentRun(run, 'pause', 'user_pause')
}

export async function resumeAgentRun(run: AgentRun) {
  return controlAgentRun(run, 'resume', 'user_resume')
}

export async function cancelHitlRun(run: AgentRun) {
  return controlAgentRun(run, 'cancel', 'user_cancel')
}

export async function listAgentTasks(args: {
  status?: string
  limit?: number
  offset?: number
  convId?: string
} = {}): Promise<AgentTask[]> {
  const params = new URLSearchParams()
  if (args.status) params.set('status', args.status)
  if (args.convId) params.set('conv_id', args.convId)
  params.set('limit', String(args.limit ?? 50))
  if (args.offset) params.set('offset', String(args.offset))
  const payload = await requestJson<{ tasks: AgentTask[] }>(`/agent-tasks?${params.toString()}`)
  return payload.tasks ?? []
}

export async function getAgentTaskStats(): Promise<TaskStats> {
  const payload = await requestJson<{ stats: TaskStats }>('/agent-tasks/stats')
  return payload.stats ?? {}
}

export async function cancelAgentTask(taskId: string): Promise<AgentTask | null> {
  const payload = await requestJson<{ task: AgentTask }>(`/agent-tasks/${encodeURIComponent(taskId)}/cancel`, {
    method: 'POST',
  })
  return payload.task ?? null
}

export async function retryAgentTask(taskId: string): Promise<AgentTask | null> {
  const payload = await requestJson<{ task: AgentTask }>(`/agent-tasks/${encodeURIComponent(taskId)}/retry`, {
    method: 'POST',
  })
  return payload.task ?? null
}

/* ──── MCP 服务器管理 ──── */

export interface MCPServerInfo {
  name: string
  transport: string
  command: string
  args: string[]
  env: string[]
  endpoint: string
  allowed_agents: string[]
  trusted: boolean
  tool_policy: Record<string, {
    read_write: string
    risk_level: string
    requires_approval: boolean
  }>
  connected?: boolean
  scopes?: string[]
  active_tools?: { name: string; original_name: string }[]
}

export interface MCPListResponse {
  mcp_enabled: boolean
  servers: MCPServerInfo[]
  total: number
}

export interface MCPServerInput {
  name: string
  transport?: string
  command?: string
  args?: string[]
  env?: string[]
  endpoint?: string
  headers_env?: Record<string, string>
  allowed_agents?: string[]
  trusted?: boolean
  tool_policy?: Record<string, {
    read_write?: string
    risk_level?: string
    requires_approval?: boolean
  }>
}

export interface MCPServerTestInput {
  transport: string
  command: string
  args?: string[]
  env?: string[]
  endpoint?: string
  headers_env?: Record<string, string>
}

export interface MCPServerTestResult {
  success: boolean
  server_info?: Record<string, unknown>
  tools: { name: string; description: string }[]
  tool_count: number
}

export async function listMCPServers(): Promise<MCPListResponse> {
  return requestJson<MCPListResponse>('/mcp/servers')
}

export async function addMCPServer(server: MCPServerInput): Promise<{ server: MCPServerInfo; message: string }> {
  return requestJson<{ server: MCPServerInfo; message: string }>('/mcp/servers', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(server),
  })
}

export async function updateMCPServer(name: string, server: MCPServerInput): Promise<{ server: MCPServerInfo; message: string }> {
  return requestJson<{ server: MCPServerInfo; message: string }>(`/mcp/servers/${encodeURIComponent(name)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(server),
  })
}

export async function deleteMCPServer(name: string): Promise<{ message: string; disconnected_sessions: number }> {
  return requestJson<{ message: string; disconnected_sessions: number }>(`/mcp/servers/${encodeURIComponent(name)}`, {
    method: 'DELETE',
  })
}

export async function testMCPServer(config: MCPServerTestInput): Promise<MCPServerTestResult> {
  return requestJson<MCPServerTestResult>('/mcp/servers/test', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  })
}

/* ──── Skill 管理 ──── */

export interface SkillCreateInput {
  name: string
  display_name?: string
  description: string
  when_to_use: string
  skill_body?: string  // 注意：字段名为 skill_body，与后端一致
  allowed_tools?: string[]
  allowed_agents?: string[]
  category?: string
  tags?: string[]
}

export async function updateSkill(name: string, enabled: boolean): Promise<{ name: string; enabled: boolean }> {
  return requestJson<{ name: string; enabled: boolean }>(`/skills/${encodeURIComponent(name)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  })
}

export async function createSkill(input: SkillCreateInput): Promise<SkillMetadata> {
  return requestJson<SkillMetadata>('/skills', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  })
}

export async function deleteSkill(name: string): Promise<{ deleted: string }> {
  return requestJson<{ deleted: string }>(`/skills/${encodeURIComponent(name)}`, {
    method: 'DELETE',
  })
}
