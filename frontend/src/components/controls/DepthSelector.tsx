import { ChevronDown, Check } from 'lucide-react'
import { useState, useRef, useEffect, useCallback } from 'react'

const DEPTH_OPTIONS = [
  { value: 'brief', label: '简短', description: '简洁回答' },
  { value: 'standard', label: '标准', description: '均衡回答' },
  { value: 'detailed', label: '详细', description: '深度回答' },
] as const

export type DepthMode = (typeof DEPTH_OPTIONS)[number]['value']

interface DepthSelectorProps {
  value: DepthMode
  onChange: (mode: DepthMode) => void
  disabled?: boolean
}

export function DepthSelector({ value, onChange, disabled = false }: DepthSelectorProps) {
  const [open, setOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)
  const containerRef = useRef<HTMLDivElement>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)

  const currentOption = DEPTH_OPTIONS.find((opt) => opt.value === value) ?? DEPTH_OPTIONS[1]

  // 点击外部关闭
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

  const openMenu = () => {
    setActiveIndex(DEPTH_OPTIONS.findIndex((opt) => opt.value === value))
    setOpen(true)
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (!open) {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault()
        openMenu()
      }
      return
    }
    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault()
        setActiveIndex((prev) => (prev + 1) % DEPTH_OPTIONS.length)
        break
      case 'ArrowUp':
        e.preventDefault()
        setActiveIndex((prev) => (prev - 1 + DEPTH_OPTIONS.length) % DEPTH_OPTIONS.length)
        break
      case 'Enter':
        e.preventDefault()
        if (activeIndex >= 0) {
          onChange(DEPTH_OPTIONS[activeIndex].value)
          setOpen(false)
        }
        break
      case 'Escape':
        e.preventDefault()
        setOpen(false)
        buttonRef.current?.focus()
        break
    }
  }

  const selectOption = (mode: DepthMode) => {
    onChange(mode)
    setOpen(false)
  }

  return (
    <div ref={containerRef} className="relative">
      <button
        ref={buttonRef}
        type="button"
        disabled={disabled}
        onClick={() => open ? setOpen(false) : openMenu()}
        onKeyDown={handleKeyDown}
        aria-haspopup="listbox"
        aria-expanded={open}
        className={`flex items-center gap-1 rounded px-2 py-1 text-xs transition ${
          disabled
            ? 'cursor-not-allowed text-zinc-300'
            : 'text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700'
        }`}
      >
        <span>深度</span>
        <span className="font-medium text-zinc-700">{currentOption.label}</span>
        <ChevronDown className={`size-3 transition ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <div
          role="listbox"
          aria-label="选择回答深度"
          className="absolute bottom-full left-0 z-30 mb-1 w-44 rounded-md border border-zinc-200 bg-white p-1 shadow-lg"
        >
          {DEPTH_OPTIONS.map((option, index) => (
            <button
              key={option.value}
              type="button"
              role="option"
              aria-selected={value === option.value}
              onClick={() => selectOption(option.value)}
              onMouseEnter={() => setActiveIndex(index)}
              className={`flex w-full items-center justify-between rounded px-3 py-2 text-left text-sm transition ${
                activeIndex === index ? 'bg-zinc-100' : ''
              } ${value === option.value ? 'font-medium text-zinc-900' : 'text-zinc-600'}`}
            >
              <div>
                <span>{option.label}</span>
                <span className="ml-2 text-xs text-zinc-400">{option.description}</span>
              </div>
              {value === option.value && <Check className="size-4 text-zinc-800" />}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
