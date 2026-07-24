export interface TokenPair {
  accessToken: string
  refreshToken?: string
}

export interface SendCodeResult {
  mockCode?: string
}

export interface Video {
  id: number
  fileName: string
  videoTitle?: string
  fileSize: number
  fileSizeDisplay?: string
  fileMd5: string
  status?: string
  currentStep?: string
  progress?: number
  errorMsg?: string
  gmtCreate: string
}

export interface UploadInit {
  uploadId?: string
  fileMd5: string
  fileName: string
  fileSize: number
  chunkSize: number
  totalChunks: number
  uploadedChunks: number[]
  status: string
  instantUpload: boolean
  resumed: boolean
  userVideoId?: number
}

export interface UploadResult {
  userVideoId: number
  fileId: number
  taskId?: number
  status: string
  reused: boolean
}

export interface AnalysisCreate {
  runId: number
  status: string
  parseTaskId?: number
  reused: boolean
}

export interface AnalysisRun {
  runId: number
  fileId: number
  status: string
  currentPhase?: string
  progress: number
  replanCount: number
  maxReplans: number
  modelCallCount: number
  reusedCallCount: number
  qualityStatus: string
  errorMsg?: string
  contextVersion?: string
  parseStatus?: string
  parseCurrentStep?: string
  parseProgress?: number
  parseRetryCount?: number
}

export interface VideoContext {
  segmentIndex: number
  startMs: number
  endMs: number
  transcript?: string
  ocrText?: string
  evidenceIds: string[]
  contextHash: string
}

export interface EvidenceItem {
  text: string
  evidenceIds: string[]
}

export interface Artifact {
  schemaVersion: string
  runId: number
  fileId: number
  overview: string
  chapters: Array<{ title: string; startMs: number; endMs: number; summary: string; evidenceIds: string[] }>
  keyPoints: EvidenceItem[]
  timeline: Array<{ startMs: number; endMs: number; event: string; evidenceIds: string[] }>
  actionItems: EvidenceItem[]
  quality: { status: string; replanRounds: number; issues: string[] }
}
