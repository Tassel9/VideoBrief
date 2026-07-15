import axios from 'axios'
import type {
  AnalysisCreate,
  AnalysisRun,
  Artifact,
  TokenPair,
  UploadInit,
  UploadResult,
  Video,
  VideoContext
} from './types'

interface Envelope<T> {
  code: number
  msg: string
  data: T
}

const http = axios.create({ baseURL: '/api', timeout: 60_000 })

http.interceptors.request.use((config) => {
  const token = localStorage.getItem('videobrief.accessToken')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

http.interceptors.response.use(
  (response) => {
    const envelope = response.data as Envelope<unknown>
    if (envelope?.code && envelope.code !== 200) return Promise.reject(new Error(envelope.msg))
    return response
  },
  (error) => {
    if (error.response?.status === 401) {
      localStorage.removeItem('videobrief.accessToken')
      localStorage.removeItem('videobrief.refreshToken')
      if (location.pathname !== '/login') location.assign('/login')
    }
    return Promise.reject(error)
  }
)

async function data<T>(promise: Promise<{ data: Envelope<T> }>): Promise<T> {
  return (await promise).data.data
}

export const api = {
  login: (phone: string, password: string) =>
    data<TokenPair>(http.post('/user/login', { phone, password })),
  videos: () => data<Video[]>(http.get('/videos', { params: { page: 1, size: 100 } })),
  video: (id: number) => data<Video>(http.get(`/videos/${id}`)),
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
  createAnalysis: (videoId: number) =>
    data<AnalysisCreate>(http.post(`/videos/${videoId}/analyses`, {})),
  analysis: (videoId: number, runId: number) =>
    data<AnalysisRun>(http.get(`/videos/${videoId}/analyses/${runId}`)),
  retryAnalysis: (videoId: number, runId: number) =>
    data<void>(http.post(`/videos/${videoId}/analyses/${runId}/retry`)),
  context: (videoId: number, startMs = 0, endMs = Number.MAX_SAFE_INTEGER) =>
    data<VideoContext[]>(http.get(`/videos/${videoId}/context`, { params: { startMs, endMs } })),
  artifact: (videoId: number, runId: number) =>
    data<Artifact>(http.get(`/videos/${videoId}/analyses/${runId}/artifact`))
}

export function errorMessage(error: unknown): string {
  if (axios.isAxiosError(error)) return error.response?.data?.msg ?? error.message
  return error instanceof Error ? error.message : '请求失败'
}
