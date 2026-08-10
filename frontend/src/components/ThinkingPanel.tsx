import { ChevronRight, Loader2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

type ThinkingPanelProps = {
  content?: string | null
  streaming?: boolean
  /** 思考耗时（毫秒），流式时为 0 或不传 */
  durationMs?: number
}

/** 格式化毫秒为人类可读的时长 */
function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} 毫秒`
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} 秒`
  const minutes = Math.floor(ms / 60000)
  const seconds = Math.round((ms % 60000) / 1000)
  return `${minutes} 分 ${seconds} 秒`
}

export function ThinkingPanel({ content, streaming = false, durationMs = 0 }: ThinkingPanelProps) {
  const [open, setOpen] = useState(false)
  const text = typeof content === 'string' ? content.trim() : ''
  const scrollRef = useRef<HTMLDivElement>(null)

  // 流式时自动滚动到底部
  useEffect(() => {
    if (streaming && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [text, streaming])

  if (!text && !streaming) {
    return null
  }

  // 流式进行中：内联展示灰色思考文本
  if (streaming) {
    return (
      <div className="mb-2 text-xs text-zinc-400 leading-relaxed">
        <div className="flex items-center gap-1.5 mb-1">
          <Loader2 className="size-3 animate-spin" />
          <span className="font-medium">思考中...</span>
        </div>
        <div
          ref={scrollRef}
          className="max-h-32 overflow-auto whitespace-pre-wrap break-words text-zinc-400"
        >
          {text || '正在分析问题...'}
        </div>
      </div>
    )
  }

  // 完成后：紧凑折叠条
  const durationLabel = durationMs > 0 ? ` (用时 ${formatDuration(durationMs)})` : ''

  return (
    <div className="mb-2">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex items-center gap-1.5 text-xs text-zinc-400 transition hover:text-zinc-600"
      >
        <ChevronRight className={`size-3 shrink-0 transition ${open ? 'rotate-90' : ''}`} />
        <span>已思考{durationLabel}</span>
      </button>
      {open && (
        <div className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded border border-zinc-100 bg-zinc-50/50 px-3 py-2 text-xs leading-relaxed text-zinc-500">
          {text}
        </div>
      )}
    </div>
  )
}
