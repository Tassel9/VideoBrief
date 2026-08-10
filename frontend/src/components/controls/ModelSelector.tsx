import { ChevronDown, Check, Zap, Plus, Sparkles } from 'lucide-react'
import { useState, useRef, useEffect, useCallback } from 'react'
import type { ModelInfo } from '../../api/docflow'

export type ModelType = string // 'auto' | model name

interface ModelSelectorProps {
  value: ModelType
  onChange: (model: ModelType) => void
  disabled?: boolean
  models: ModelInfo[]
  onConfigureCustom?: () => void
}

function costLabel(model: ModelInfo): string {
  return `${Number(model.cost_ratio ?? 1).toFixed(2)}x`
}

function modelBadges(model: ModelInfo): Array<{ label: string; className: string }> {
  const tags = new Set(model.tags ?? [])
  const badges: Array<{ label: string; className: string }> = []
  if (tags.has('promo') || tags.has('beta') || tags.has('preview')) {
    badges.push({ label: '限时折扣', className: 'bg-red-50 text-red-500' })
  }
  if (tags.has('new')) {
    badges.push({ label: 'NEW', className: 'bg-blue-50 text-blue-600' })
  }
  if (tags.has('recommended')) {
    badges.push({ label: '推荐', className: 'bg-emerald-50 text-emerald-600' })
  }
  if (tags.has('hot')) {
    badges.push({ label: '热门', className: 'bg-orange-50 text-orange-600' })
  }
  if (tags.has('custom')) {
    badges.push({ label: '自定义', className: 'bg-zinc-100 text-zinc-600' })
  }
  return badges.slice(0, 2)
}

function modelColor(provider: string): string {
  const colors: Record<string, string> = {
    deepseek: 'text-emerald-500',
    glm: 'text-blue-500',
    minimax: 'text-purple-500',
    moonshot: 'text-amber-500',
    qwen: 'text-cyan-500',
    openai: 'text-green-500',
  }
  return colors[provider.toLowerCase()] ?? 'text-zinc-500'
}

function costColor(model: ModelInfo): string {
  if (model.cost_ratio <= 0.3) return 'text-emerald-600'
  if (model.cost_ratio >= 1) return 'text-amber-600'
  return 'text-zinc-500'
}

export function ModelSelector({ value, onChange, disabled = false, models, onConfigureCustom }: ModelSelectorProps) {
  const [open, setOpen] = useState(false)
  const containerRef = useRef<HTMLDivElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)

  const isAuto = value === 'auto'
  const selectedModel = models.find((m) => m.name === value)
  const buttonLabel = isAuto ? 'Auto' : (selectedModel?.name ?? 'Auto')

  const handleClickOutside = useCallback((event: MouseEvent) => {
    if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
      setOpen(false)
    }
  }, [])

  useEffect(() => {
    if (open) {
      document.addEventListener('mousedown', handleClickOutside)
      return () => document.removeEventListener('mousedown', handleClickOutside)
    }
  }, [open, handleClickOutside])

  const handleToggleAuto = () => {
    onChange(isAuto ? (models[0]?.name ?? 'auto') : 'auto')
  }

  const selectModel = (modelName: string) => {
    onChange(modelName)
    setOpen(false)
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      setOpen(false)
    }
  }

  return (
    <div ref={containerRef} className="relative" onKeyDown={handleKeyDown}>
      <button
        type="button"
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="dialog"
        aria-expanded={open}
        className={`flex items-center gap-1 rounded px-2 py-1 text-xs transition ${
          disabled
            ? 'cursor-not-allowed text-zinc-300'
            : 'text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700'
        }`}
      >
        <span className="font-medium text-zinc-700">{buttonLabel}</span>
        <ChevronDown className={`size-3 transition ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div
            ref={panelRef}
            className="absolute bottom-full left-0 z-50 mb-2 w-72 rounded-xl border border-zinc-200 bg-white shadow-xl"
          >
            <div className="flex items-center justify-between border-b border-zinc-100 px-4 py-3">
              <div className="flex items-center gap-2">
                <Sparkles className="size-4 text-zinc-500" />
                <span className="text-sm font-semibold text-zinc-800">自动模式</span>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={isAuto}
                onClick={handleToggleAuto}
                className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full transition-colors ${
                  isAuto ? 'bg-zinc-900' : 'bg-zinc-200'
                }`}
              >
                <span
                  className={`inline-block size-4 rounded-full bg-white shadow-sm transition-transform ${
                    isAuto ? 'translate-x-[18px]' : 'translate-x-[2px]'
                  }`}
                />
              </button>
            </div>

            <div className="py-1" data-testid="model-list">
              <button
                type="button"
                onClick={() => selectModel('auto')}
                className={`flex w-full items-center gap-3 px-4 py-2.5 text-left text-sm transition hover:bg-zinc-50 ${
                  isAuto ? 'bg-zinc-50' : ''
                }`}
              >
                <div className="flex size-7 items-center justify-center rounded-md bg-zinc-100">
                  <Zap className="size-3.5 text-zinc-600" />
                </div>
                <span className={`flex-1 font-medium ${isAuto ? 'text-zinc-900' : 'text-zinc-700'}`}>
                  Auto
                </span>
                <span className="text-xs text-zinc-400">智能</span>
                {isAuto && <Check className="size-4 shrink-0 text-zinc-800" />}
              </button>

              <div className="mx-4 my-1 border-t border-zinc-100" />

              {models.length === 0 ? (
                <div className="px-4 py-3 text-center text-xs text-zinc-400">
                  未检测到模型配置
                  <br />
                  请检查 MODELS 环境变量
                </div>
              ) : (
                models.map((model) => {
                  const selected = value === model.name
                  const badges = modelBadges(model)
                  return (
                    <button
                      key={model.name}
                      type="button"
                      onClick={() => selectModel(model.name)}
                      className={`flex w-full items-center gap-3 px-4 py-2.5 text-left text-sm transition hover:bg-zinc-50 ${
                        selected ? 'bg-zinc-50' : ''
                      } ${isAuto && !selected ? 'opacity-50' : ''}`}
                    >
                      <div className={`flex size-7 items-center justify-center rounded-md bg-zinc-100 ${modelColor(model.provider)}`}>
                        <Sparkles className="size-3.5" />
                      </div>
                      <span className={`min-w-0 flex-1 truncate font-medium ${selected ? 'text-zinc-900' : 'text-zinc-700'}`}>
                        {model.name}
                      </span>
                      {badges.map((badge) => (
                        <span key={badge.label} className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium ${badge.className}`}>
                          {badge.label}
                        </span>
                      ))}
                      <span className={`shrink-0 text-xs ${costColor(model)}`}>{costLabel(model)}</span>
                      {selected && <Check className="size-4 shrink-0 text-zinc-800" />}
                    </button>
                  )
                })
              )}
            </div>

            <div className="border-t border-zinc-100 px-4 py-2.5">
              <button
                type="button"
                onClick={() => {
                  setOpen(false)
                  onConfigureCustom?.()
                }}
                className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-sm text-zinc-500 transition hover:bg-zinc-50 hover:text-zinc-700"
              >
                <Plus className="size-4" />
                <span>配置自定义模型</span>
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
