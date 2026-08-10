import { MessageSquare, Trash2 } from 'lucide-react'

export interface Conversation {
  id: string
  title: string
  createdAt: string
  updatedAt: string
  messageCount: number
}

interface ConversationListProps {
  conversations: Conversation[]
  currentId?: string
  onSelect: (conv: Conversation) => void
  onDelete: (convId: string) => void
}

function formatTime(iso: string): string {
  try {
    const date = new Date(iso)
    const now = new Date()
    const diffMs = now.getTime() - date.getTime()
    const diffMins = Math.floor(diffMs / 60000)
    if (diffMins < 1) return '刚刚'
    if (diffMins < 60) return `${diffMins}分钟前`
    const diffHours = Math.floor(diffMins / 60)
    if (diffHours < 24) return `${diffHours}小时前`
    const diffDays = Math.floor(diffHours / 24)
    if (diffDays < 7) return `${diffDays}天前`
    return date.toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })
  } catch {
    return ''
  }
}

export function ConversationList({ conversations, currentId, onSelect, onDelete }: ConversationListProps) {
  if (conversations.length === 0) {
    return (
      <div className="px-4 py-6 text-center">
        <p className="text-xs text-zinc-400">暂无对话历史</p>
        <p className="mt-1 text-xs text-zinc-400">新建对话后自动记录</p>
      </div>
    )
  }

  return (
    <div className="flex flex-col">
      {conversations.map((conv) => (
        <div
          key={conv.id}
          className={`group flex items-center gap-2 px-4 py-2.5 transition cursor-pointer ${
            conv.id === currentId
              ? 'bg-zinc-100 border-l-2 border-zinc-800'
              : 'border-l-2 border-transparent hover:bg-zinc-50'
          }`}
          onClick={() => onSelect(conv)}
        >
          <MessageSquare className="size-3.5 shrink-0 text-zinc-400" />
          <div className="min-w-0 flex-1">
            <p className={`truncate text-sm ${conv.id === currentId ? 'font-medium text-zinc-900' : 'text-zinc-600'}`}>
              {conv.title || '新对话'}
            </p>
            <p className="text-xs text-zinc-400">
              {formatTime(conv.updatedAt)} · {conv.messageCount} 条消息
            </p>
          </div>
          <button
            type="button"
            title="删除对话"
            onClick={(e) => {
              e.stopPropagation()
              onDelete(conv.id)
            }}
            className="flex size-5 shrink-0 items-center justify-center rounded text-zinc-300 opacity-0 transition hover:bg-zinc-200 hover:text-red-500 group-hover:opacity-100"
          >
            <Trash2 className="size-3" />
          </button>
        </div>
      ))}
    </div>
  )
}
