import {
  AlertCircle,
  CheckCircle2,
  FileAudio,
  FileImage,
  Film,
  Loader2,
  RefreshCw,
  RotateCcw,
  Trash2,
} from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ApiError,
  type MediaAsset,
  type VideoContextResponse,
  deleteMedia,
  getVideoContext,
  listMedia,
  mediaContentUrl,
  retryMediaTask,
} from '../api/docflow'

type Props = {
  convId?: string
  refreshKey?: string
}

const activeStatuses = new Set(['queued', 'processing', 'retrying'])

export default function MediaLibraryPanel({ convId, refreshKey = '' }: Props) {
  const [items, setItems] = useState<MediaAsset[]>([])
  const [selected, setSelected] = useState<MediaAsset | null>(null)
  const [timeline, setTimeline] = useState<VideoContextResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const videoRef = useRef<HTMLVideoElement>(null)

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true)
    try {
      const media = await listMedia({ convId })
      setItems(media)
      setSelected((current) => current
        ? media.find((item) => item.media_id === current.media_id) ?? null
        : media[0] ?? null)
      setError('')
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      if (!quiet) setLoading(false)
    }
  }, [convId])

  useEffect(() => {
    void load()
  }, [load, refreshKey])

  useEffect(() => {
    if (!items.some((item) => activeStatuses.has(item.latest_task?.status ?? ''))) return
    const timer = window.setInterval(() => void load(true), 2000)
    return () => window.clearInterval(timer)
  }, [items, load])

  useEffect(() => {
    setTimeline(null)
    if (!selected || selected.modality !== 'video' || selected.latest_task?.status !== 'completed') return
    void getVideoContext(selected.media_id, { convId })
      .then(setTimeline)
      .catch((reason) => {
        if (!(reason instanceof ApiError && reason.status === 404)) setError(errorMessage(reason))
      })
  }, [convId, selected])

  async function remove(item: MediaAsset) {
    if (!window.confirm(`删除“${item.filename}”及其分析结果？此操作不可撤销。`)) return
    try {
      await deleteMedia(item.media_id, { convId })
      if (selected?.media_id === item.media_id) {
        setSelected(null)
        setTimeline(null)
      }
      await load(true)
    } catch (reason) {
      setError(errorMessage(reason))
    }
  }

  async function retry(item: MediaAsset) {
    const taskId = item.latest_task?.task_id
    if (!taskId) return
    try {
      await retryMediaTask(taskId, { convId })
      await load(true)
    } catch (reason) {
      setError(errorMessage(reason))
    }
  }

  function seek(timestampMs: number) {
    if (!videoRef.current) return
    videoRef.current.currentTime = timestampMs / 1000
    void videoRef.current.play()
  }

  return (
    <section className="mx-auto grid max-w-6xl gap-5 p-5 lg:grid-cols-[minmax(260px,0.8fr)_minmax(0,1.6fr)]">
      <div className="min-w-0">
        <div className="mb-3 flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-zinc-900">媒体材料</h2>
            <p className="mt-0.5 text-xs text-zinc-500">视频、音频与图片的持久化处理记录</p>
          </div>
          <button type="button" title="刷新" onClick={() => void load()} className="rounded-md p-2 text-zinc-500 hover:bg-zinc-100">
            <RefreshCw className="size-4" />
          </button>
        </div>

        {error ? (
          <div className="mb-3 flex gap-2 rounded-md border border-red-200 bg-red-50 p-2.5 text-xs text-red-700">
            <AlertCircle className="size-4 shrink-0" />
            <span>{error}</span>
          </div>
        ) : null}

        {loading ? (
          <div className="flex items-center gap-2 py-8 text-sm text-zinc-500"><Loader2 className="size-4 animate-spin" />正在读取媒体库</div>
        ) : items.length === 0 ? (
          <div className="rounded-lg border border-dashed border-zinc-300 bg-zinc-50 px-4 py-8 text-center text-sm text-zinc-500">
            从输入框左下角上传视频、音频或图片。
          </div>
        ) : (
          <div className="space-y-2">
            {items.map((item) => (
              <MediaRow
                key={item.media_id}
                item={item}
                active={selected?.media_id === item.media_id}
                onSelect={() => setSelected(item)}
                onDelete={() => void remove(item)}
                onRetry={() => void retry(item)}
              />
            ))}
          </div>
        )}
      </div>

      <div className="min-w-0 rounded-xl border border-zinc-200 bg-zinc-50 p-4">
        {!selected ? (
          <div className="flex min-h-48 items-center justify-center text-sm text-zinc-500">选择一项材料查看详情</div>
        ) : (
          <>
            <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0">
                <h3 className="truncate text-sm font-semibold text-zinc-900">{selected.filename}</h3>
                <p className="mt-1 text-xs text-zinc-500">{formatBytes(selected.size_bytes)} · {selected.content_type || selected.modality}</p>
              </div>
              <TaskBadge asset={selected} />
            </div>

            {selected.modality === 'video' ? (
              <video
                ref={videoRef}
                controls
                preload="metadata"
                src={mediaContentUrl(selected.media_id, { convId })}
                className="aspect-video w-full rounded-lg bg-zinc-900 object-contain"
              />
            ) : selected.modality === 'audio' ? (
              <audio controls preload="metadata" src={mediaContentUrl(selected.media_id, { convId })} className="w-full" />
            ) : (
              <img src={mediaContentUrl(selected.media_id, { convId })} alt={selected.filename} className="max-h-72 w-full rounded-lg bg-white object-contain" />
            )}

            {selected.modality === 'video' ? (
              <Timeline asset={selected} context={timeline} onSeek={seek} />
            ) : selected.latest_extraction?.text ? (
              <div className="mt-4 rounded-lg border border-zinc-200 bg-white p-3">
                <p className="mb-2 text-xs font-semibold text-zinc-700">抽取结果</p>
                <p className="max-h-44 overflow-y-auto whitespace-pre-wrap text-xs leading-5 text-zinc-600">{selected.latest_extraction.text}</p>
              </div>
            ) : null}
          </>
        )}
      </div>
    </section>
  )
}

function MediaRow({
  item,
  active,
  onSelect,
  onDelete,
  onRetry,
}: {
  item: MediaAsset
  active: boolean
  onSelect: () => void
  onDelete: () => void
  onRetry: () => void
}) {
  const task = item.latest_task
  const progress = Math.round(Math.max(0, Math.min(1, task?.progress ?? 0)) * 100)
  return (
    <div className={`rounded-lg border p-3 transition ${active ? 'border-zinc-500 bg-zinc-50' : 'border-zinc-200 bg-white hover:border-zinc-300'}`}>
      <button type="button" onClick={onSelect} className="flex w-full items-start gap-3 text-left">
        <span className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-md bg-zinc-100 text-zinc-600">
          <MediaIcon modality={item.modality} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium text-zinc-800">{item.filename}</span>
          <span className="mt-0.5 block text-xs text-zinc-500">{task ? taskLabel(task.stage, task.status) : extractionLabel(item)}</span>
        </span>
      </button>
      {task && activeStatuses.has(task.status) ? (
        <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-zinc-100">
          <div className="h-full rounded-full bg-blue-500 transition-all" style={{ width: `${progress}%` }} />
        </div>
      ) : null}
      <div className="mt-2 flex justify-end gap-1">
        {task?.status === 'failed' ? (
          <button type="button" onClick={onRetry} className="flex items-center gap-1 rounded px-2 py-1 text-xs text-zinc-600 hover:bg-zinc-100">
            <RotateCcw className="size-3.5" />重试
          </button>
        ) : null}
        <button type="button" onClick={onDelete} className="flex items-center gap-1 rounded px-2 py-1 text-xs text-red-600 hover:bg-red-50">
          <Trash2 className="size-3.5" />删除
        </button>
      </div>
    </div>
  )
}

function Timeline({ asset, context, onSeek }: { asset: MediaAsset; context: VideoContextResponse | null; onSeek: (ms: number) => void }) {
  const task = asset.latest_task
  if (task?.status === 'failed') {
    return <div className="mt-4 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700">{task.error || '视频处理失败'}</div>
  }
  if (task?.status !== 'completed') {
    return (
      <div className="mt-4 rounded-lg border border-blue-100 bg-blue-50 p-3">
        <div className="flex items-center gap-2 text-xs font-medium text-blue-800"><Loader2 className="size-4 animate-spin" />{task ? taskLabel(task.stage, task.status) : '等待处理'}</div>
        <p className="mt-1 text-xs text-blue-700">ASR 与关键帧 OCR 会并行执行，完成后在这里生成统一时间线。</p>
      </div>
    )
  }
  if (!context) {
    return <div className="mt-4 flex items-center gap-2 py-4 text-xs text-zinc-500"><Loader2 className="size-4 animate-spin" />正在读取视频时间线</div>
  }
  return (
    <div className="mt-4">
      <div className="mb-2 flex items-center justify-between">
        <p className="text-xs font-semibold text-zinc-700">VideoContext 时间线</p>
        <span className="text-[11px] text-zinc-400">{context.segments.length} 段</span>
      </div>
      {context.video_context.summary ? (
        <p className="mb-3 rounded-md border border-zinc-200 bg-white p-2.5 text-xs leading-5 text-zinc-600">{context.video_context.summary}</p>
      ) : null}
      <div className="max-h-64 space-y-2 overflow-y-auto pr-1">
        {context.segments.map((segment, index) => {
          const visual = [...segment.ocr_texts, ...segment.captions].filter(Boolean).join(' · ')
          return (
            <button key={segment.segment_id ?? index} type="button" onClick={() => onSeek(segment.start_ms)} className="w-full rounded-lg border border-zinc-200 bg-white p-2.5 text-left hover:border-zinc-400">
              <span className="text-[11px] font-semibold text-blue-600">{formatTimestamp(segment.start_ms)} – {formatTimestamp(segment.end_ms)}</span>
              {segment.transcript ? <span className="mt-1 block text-xs leading-5 text-zinc-700">{segment.transcript}</span> : null}
              {visual ? <span className="mt-1 block text-[11px] leading-4 text-zinc-500">画面：{visual}</span> : null}
            </button>
          )
        })}
      </div>
    </div>
  )
}

function TaskBadge({ asset }: { asset: MediaAsset }) {
  const status = asset.latest_task?.status ?? asset.latest_extraction?.status ?? 'ready'
  const good = status === 'completed' || status === 'success' || status === 'skipped' || status === 'ready'
  const failed = status === 'failed'
  return (
    <span className={`inline-flex items-center gap-1 rounded-full px-2 py-1 text-[11px] font-medium ${good ? 'bg-emerald-50 text-emerald-700' : failed ? 'bg-red-50 text-red-700' : 'bg-blue-50 text-blue-700'}`}>
      {good ? <CheckCircle2 className="size-3" /> : failed ? <AlertCircle className="size-3" /> : <Loader2 className="size-3 animate-spin" />}
      {statusLabel(status)}
    </span>
  )
}

function MediaIcon({ modality }: { modality: string }) {
  if (modality === 'video') return <Film className="size-4" />
  if (modality === 'audio') return <FileAudio className="size-4" />
  return <FileImage className="size-4" />
}

function extractionLabel(item: MediaAsset): string {
  return item.latest_extraction?.text ? '抽取完成' : item.latest_extraction?.error || '原文件已保存'
}

function taskLabel(stage: string, status: string): string {
  if (status === 'failed') return '处理失败'
  if (status === 'completed') return '时间线已生成'
  const labels: Record<string, string> = {
    queued: '等待处理', probing: '读取视频信息', asr: '语音识别', frames: '关键帧 OCR',
    multimodal: 'ASR 与关键帧 OCR 并行处理',
    merging: '合并时间线', indexing: '写入检索索引', analyzing: 'Agent 分析', evaluating: '结果校验',
  }
  return labels[stage] ?? status
}

function statusLabel(status: string): string {
  if (status === 'completed' || status === 'success' || status === 'ready') return '可用'
  if (status === 'failed') return '失败'
  if (status === 'cancelled') return '已取消'
  return '处理中'
}

function formatTimestamp(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
    : `${minutes}:${String(seconds).padStart(2, '0')}`
}

function formatBytes(value: number): string {
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / 1024 / 1024).toFixed(1)} MB`
}

function errorMessage(reason: unknown): string {
  return reason instanceof Error ? reason.message : '媒体库请求失败'
}
