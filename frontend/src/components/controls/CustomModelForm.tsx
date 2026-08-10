import { X } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import type { CustomModelInput } from '../../api/docflow'

interface CustomModelFormProps {
  open: boolean
  onClose: () => void
  onSubmit: (model: CustomModelInput) => Promise<void>
}

export function CustomModelForm({ open, onClose, onSubmit }: CustomModelFormProps) {
  const [name, setName] = useState('')
  const [modelId, setModelId] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [contextWindow, setContextWindow] = useState(4096)
  const [maxOutputTokens, setMaxOutputTokens] = useState(4096)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  if (!open) return null

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      await onSubmit({
        name: name.trim(),
        provider: 'openai-compatible',
        api_key: apiKey.trim(),
        base_url: baseUrl.trim(),
        model_id: modelId.trim(),
        context_window: contextWindow,
        max_output_tokens: maxOutputTokens,
        capabilities: ['chat'],
      })
      setName('')
      setModelId('')
      setBaseUrl('')
      setApiKey('')
      setContextWindow(4096)
      setMaxOutputTokens(4096)
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-zinc-950/30 px-4">
      <form onSubmit={handleSubmit} className="w-full max-w-md rounded-md border border-zinc-200 bg-white p-4 shadow-xl">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-sm font-semibold text-zinc-900">配置自定义模型</h2>
          <button type="button" onClick={onClose} className="rounded p-1 text-zinc-400 transition hover:bg-zinc-100 hover:text-zinc-700">
            <X className="size-4" />
          </button>
        </div>

        <div className="space-y-3">
          <label className="block">
            <span className="text-xs font-medium text-zinc-600">显示名称</span>
            <input value={name} onChange={(e) => setName(e.target.value)} required className="mt-1 h-9 w-full rounded-md border border-zinc-200 px-3 text-sm outline-none focus:border-zinc-400" />
          </label>
          <label className="block">
            <span className="text-xs font-medium text-zinc-600">Model ID</span>
            <input value={modelId} onChange={(e) => setModelId(e.target.value)} required className="mt-1 h-9 w-full rounded-md border border-zinc-200 px-3 text-sm outline-none focus:border-zinc-400" />
          </label>
          <label className="block">
            <span className="text-xs font-medium text-zinc-600">Base URL</span>
            <input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} required placeholder="https://api.example.com/v1" className="mt-1 h-9 w-full rounded-md border border-zinc-200 px-3 text-sm outline-none focus:border-zinc-400" />
          </label>
          <label className="block">
            <span className="text-xs font-medium text-zinc-600">API Key</span>
            <input value={apiKey} onChange={(e) => setApiKey(e.target.value)} required type="password" className="mt-1 h-9 w-full rounded-md border border-zinc-200 px-3 text-sm outline-none focus:border-zinc-400" />
          </label>
          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="text-xs font-medium text-zinc-600">上下文窗口</span>
              <input value={contextWindow} onChange={(e) => setContextWindow(Number(e.target.value))} min={1024} type="number" className="mt-1 h-9 w-full rounded-md border border-zinc-200 px-3 text-sm outline-none focus:border-zinc-400" />
            </label>
            <label className="block">
              <span className="text-xs font-medium text-zinc-600">输出上限</span>
              <input value={maxOutputTokens} onChange={(e) => setMaxOutputTokens(Number(e.target.value))} min={256} type="number" className="mt-1 h-9 w-full rounded-md border border-zinc-200 px-3 text-sm outline-none focus:border-zinc-400" />
            </label>
          </div>
          {error && <p className="rounded-md bg-red-50 px-3 py-2 text-xs text-red-700">{error}</p>}
        </div>

        <div className="mt-4 flex justify-end gap-2">
          <button type="button" onClick={onClose} className="rounded-md px-3 py-2 text-sm text-zinc-600 transition hover:bg-zinc-100">取消</button>
          <button type="submit" disabled={busy} className="rounded-md bg-zinc-950 px-3 py-2 text-sm font-medium text-white transition hover:bg-zinc-800 disabled:opacity-50">
            {busy ? '保存中' : '保存'}
          </button>
        </div>
      </form>
    </div>
  )
}
