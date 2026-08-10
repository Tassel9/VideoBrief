import { Download, Copy, Check, FileText } from 'lucide-react'
import { useState } from 'react'
import { buildDownloadUrl } from './downloadUrl'

export interface GeneratedFile {
  filename: string
  format: string
  size: number
  download_url: string
  mime_type: string
}

const LABELS: Record<string, string> = {
  docx: 'Word', pdf: 'PDF', html: 'HTML', md: 'Markdown', txt: 'TXT',
}
const COLORS: Record<string, string> = {
  docx: 'bg-blue-50 text-blue-700', pdf: 'bg-red-50 text-red-700',
  html: 'bg-orange-50 text-orange-700', md: 'bg-purple-50 text-purple-700',
  txt: 'bg-zinc-50 text-zinc-700',
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function DownloadCard({ file }: { file: GeneratedFile }) {
  const [copied, setCopied] = useState(false)
  const downloadUrl = buildDownloadUrl(file.download_url)

  const handleCopy = () => {
    navigator.clipboard.writeText(downloadUrl)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  return (
    <div className="mt-2 flex items-center gap-3 rounded-md border border-green-200 bg-green-50/60 px-4 py-2.5">
      <FileText className="h-5 w-5 shrink-0 text-green-600" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium text-zinc-800">{file.filename}</div>
        <div className="flex items-center gap-2 text-xs text-zinc-500">
          <span className={`rounded px-1.5 py-0.5 font-medium ${COLORS[file.format] ?? 'bg-zinc-50 text-zinc-700'}`}>
            {LABELS[file.format] ?? file.format.toUpperCase()}
          </span>
          <span>{formatSize(file.size)}</span>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <a
          href={downloadUrl}
          download={file.filename}
          className="flex items-center gap-1.5 rounded bg-green-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-green-700 transition-colors"
        >
          <Download className="h-3.5 w-3.5" />
          下载
        </a>
        <button
          onClick={handleCopy}
          className="rounded p-1.5 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-600"
          title="复制链接"
        >
          {copied ? <Check className="h-3.5 w-3.5 text-green-600" /> : <Copy className="h-3.5 w-3.5" />}
        </button>
      </div>
    </div>
  )
}
