import axios, { AxiosHeaders } from 'axios'
import type {
  AnalysisCreate,
  AnalysisRun,
  Artifact,
  TokenPair,
  SendCodeResult,
  UploadInit,
  UploadResult,
  Video,
  VideoContext
} from './types'
import { createSingleFlightRefresh } from './auth-refresh'

interface Envelope<T> {
  code: number
  msg: string
  data: T
}

const http = axios.create({ baseURL: '/api', timeout: 60_000 })
const refreshClient = axios.create({ baseURL: '/api', timeout: 15_000 })
const ACCESS_KEY = 'videobrief.accessToken'
const REFRESH_KEY = 'videobrief.refreshToken'
let sessionCleanupStarted = false

http.interceptors.request.use((config) => {
  const token = localStorage.getItem(ACCESS_KEY)
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

http.interceptors.response.use(
  (response) => {
    const envelope = response.data as Envelope<unknown>
    if (envelope?.code && envelope.code !== 200) return Promise.reject(new Error(envelope.msg))
    return response
  },
  async (error) => {
    const original = error.config as (typeof error.config & { _retry?: boolean }) | undefined
    if (error.response?.status !== 401 || !original || original._retry || original.url?.includes('/user/refresh')) {
      if (error.response?.status === 401) clearSessionOnce()
      return Promise.reject(error)
    }
    const refreshToken = localStorage.getItem(REFRESH_KEY)
    if (!refreshToken) {
      clearSessionOnce()
      return Promise.reject(error)
    }
    original._retry = true
    try {
      const accessToken = await refreshAccessToken(refreshToken)
      const headers = AxiosHeaders.from(original.headers)
      headers.set('Authorization', `Bearer ${accessToken}`)
      original.headers = headers
      return http.request(original)
    } catch (refreshError) {
      clearSessionOnce()
      return Promise.reject(refreshError)
    }
  }
)

const refreshAccessToken = createSingleFlightRefresh((refreshToken: string): Promise<string> => {
  return refreshClient.post<Envelope<TokenPair>>('/user/refresh', undefined, {
      headers: { Authorization: `Bearer ${refreshToken}` }
    }).then((response) => {
      if (response.data.code !== 200 || !response.data.data?.accessToken) {
        throw new Error(response.data.msg || '刷新登录状态失败')
      }
      const tokens = response.data.data
      localStorage.setItem(ACCESS_KEY, tokens.accessToken)
      if (tokens.refreshToken) localStorage.setItem(REFRESH_KEY, tokens.refreshToken)
      return tokens.accessToken
    })
})

function clearSessionOnce() {
  if (sessionCleanupStarted) return
  sessionCleanupStarted = true
  localStorage.removeItem(ACCESS_KEY)
  localStorage.removeItem(REFRESH_KEY)
  if (location.pathname !== '/login') location.assign('/login')
}

export function markSessionActive() {
  sessionCleanupStarted = false
}

async function data<T>(promise: Promise<{ data: Envelope<T> }>): Promise<T> {
  return (await promise).data.data
}

export const api = {
  login: (phone: string, password: string) =>
    data<TokenPair>(http.post('/user/login', { phone, password })),
  sendCode: (phone: string) =>
    data<SendCodeResult>(http.post('/user/send-code', undefined, { params: { phone } })),
  register: (phone: string, password: string, code: string) =>
    data<unknown>(http.post('/user/register', { phone, password, code })),
  videos: () => data<Video[]>(http.get('/videos', { params: { page: 1, size: 100 } })),
  video: (id: number, signal?: AbortSignal) => data<Video>(http.get(`/videos/${id}`, { signal })),
  initUpload: (payload: Record<string, unknown>) =>
    data<UploadInit>(http.post('/videos/upload/init', payload)),
  uploadChunk: (uploadId: string, chunkIndex: number, chunkMd5: string, chunk: Blob) => {
    const form = new FormData()
    form.append('uploadId', uploadId)
    form.append('chunkIndex', String(chunkIndex))
    form.append('chunkMd5', chunkMd5)
    form.append('chunk', chunk, `chunk-${chunkIndex}`)
    return data<void>(http.post('/videos/upload/chunk', form))
  },
  completeUpload: (uploadId: string) =>
    data<UploadResult>(http.post('/videos/upload/complete', { uploadId })),
  createAnalysis: (videoId: number, force = false, idempotencyKey?: string) =>
    data<AnalysisCreate>(http.post(`/videos/${videoId}/analyses`, { force }, {
      headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined
    })),
  analysis: (videoId: number, runId: number, signal?: AbortSignal) =>
    data<AnalysisRun>(http.get(`/videos/${videoId}/analyses/${runId}`, { signal })),
  retryAnalysis: (videoId: number, runId: number) =>
    data<void>(http.post(`/videos/${videoId}/analyses/${runId}/retry`)),
  context: (videoId: number, startMs = 0, endMs = Number.MAX_SAFE_INTEGER, signal?: AbortSignal) =>
    data<VideoContext[]>(http.get(`/videos/${videoId}/context`, { params: { startMs, endMs }, signal })),
  artifact: (videoId: number, runId: number, signal?: AbortSignal) =>
    data<Artifact>(http.get(`/videos/${videoId}/analyses/${runId}/artifact`, { signal }))
}

export function errorMessage(error: unknown): string {
  if (axios.isAxiosError(error)) return error.response?.data?.msg ?? error.message
  return error instanceof Error ? error.message : '请求失败'
}
