import {
  Braces,
  ChevronDown,
  ChevronRight,
  FileText,
  List,
  Puzzle,
  Cable,
  Pencil,
  Trash2,
  Check,
  X,
  Plus,
  Wifi,
  Loader2,
  RefreshCw,
  Play,
} from 'lucide-react'
import { useState, useEffect, useCallback } from 'react'
import {
  listSkills,
  listMCPServers,
  addMCPServer,
  deleteMCPServer,
  testMCPServer,
  updateSkill,
  deleteSkill,
  type SkillMetadata,
  type MCPServerInfo,
} from '../../api/docflow'

/* ──── 类型 ──── */

export interface PromptTemplate {
  id: string
  name: string
  prompt: string
  isBuiltin: boolean
}

interface SkillItem {
  name: string
  displayName?: string
  description?: string
  enabled: boolean
  isBuiltin: boolean  // Phase 0: 区分内置/自定义
}

/* ──── 常量 ──── */

const CUSTOM_PROMPTS_KEY = 'docflow_custom_prompts'
const SKILLS_KEY = 'docflow_skills'

function fallbackSkillItems(builtinTemplates: PromptTemplate[]): SkillItem[] {
  return builtinTemplates.map((t) => ({ name: t.name, displayName: t.name, enabled: true, isBuiltin: true }))
}

function mergeRegistrySkills(registrySkills: SkillMetadata[], previousSkills: SkillItem[]): SkillItem[] {
  const previousEnabled = new Map(previousSkills.map((skill) => [skill.name, skill.enabled]))
  return registrySkills.map((skill) => ({
    name: skill.name,
    displayName: skill.display_name || skill.name,
    description: skill.description,
    // 优先使用 API 返回的 enabled（持久化状态），其次用 localStorage（向后兼容）
    enabled: skill.enabled ?? previousEnabled.get(skill.name) ?? true,
    isBuiltin: skill.is_builtin ?? true,
  }))
}

/* ──── 折叠面板 ──── */

function CollapsibleSection({
  title,
  icon: Icon,
  defaultOpen = true,
  action,
  children,
}: {
  title: string
  icon: React.ComponentType<{ className?: string }>
  defaultOpen?: boolean
  action?: React.ReactNode
  children: React.ReactNode
}) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div className="border-b border-zinc-100 pb-3">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between py-2 text-xs font-semibold uppercase tracking-wide text-zinc-500 transition hover:text-zinc-700"
      >
        <span className="flex items-center gap-2">
          <Icon className="size-3.5" />
          {title}
        </span>
        <span className="flex items-center gap-1">
          {action}
          {open ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
        </span>
      </button>
      {open && <div className="space-y-1">{children}</div>}
    </div>
  )
}

/* ──── Prompt 项 ──── */

function PromptItem({
  template,
  onUse,
  onSave,
  onDelete,
}: {
  template: PromptTemplate
  onUse: (tpl: PromptTemplate) => void
  onSave: (id: string, name: string, prompt: string) => void
  onDelete: (id: string) => void
}) {
  const [editing, setEditing] = useState(false)
  const [editName, setEditName] = useState(template.name)
  const [editPrompt, setEditPrompt] = useState(template.prompt)
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false)

  const handleStartEdit = (e: React.MouseEvent) => {
    e.stopPropagation()
    setEditName(template.name)
    setEditPrompt(template.prompt)
    setEditing(true)
  }

  const handleSave = (e: React.MouseEvent) => {
    e.stopPropagation()
    const trimmedName = editName.trim()
    const trimmedPrompt = editPrompt.trim()
    if (!trimmedName || !trimmedPrompt) return
    onSave(template.id, trimmedName, trimmedPrompt)
    setEditing(false)
  }

  const handleCancel = (e: React.MouseEvent) => {
    e.stopPropagation()
    setEditing(false)
    setShowDeleteConfirm(false)
  }

  if (editing) {
    return (
      <div className="rounded border border-zinc-200 bg-zinc-50 p-2" onClick={(e) => e.stopPropagation()}>
        <input
          value={editName}
          onChange={(e) => setEditName(e.target.value)}
          placeholder="模板名称"
          className="mb-1.5 w-full rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
          autoFocus
        />
        <textarea
          value={editPrompt}
          onChange={(e) => setEditPrompt(e.target.value)}
          placeholder="Prompt 内容"
          rows={3}
          className="mb-2 w-full resize-none rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
        />
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={handleSave}
            disabled={!editName.trim() || !editPrompt.trim()}
            className="flex items-center gap-1 rounded bg-zinc-800 px-2.5 py-1 text-xs text-white transition hover:bg-zinc-700 disabled:bg-zinc-300"
          >
            <Check className="size-3" /> 保存
          </button>
          <button
            type="button"
            onClick={handleCancel}
            className="flex items-center gap-1 rounded px-2.5 py-1 text-xs text-zinc-500 transition hover:bg-zinc-100"
          >
            <X className="size-3" /> 取消
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="group relative flex w-full items-center rounded px-2 py-1.5 text-sm transition hover:bg-zinc-100">
      <button
        type="button"
        onClick={() => onUse(template)}
        className="flex flex-1 items-center justify-between min-w-0"
      >
        <span className={`truncate ${template.isBuiltin ? 'text-zinc-600' : 'text-zinc-700'}`}>
          {template.isBuiltin && (
            <span className="mr-1 text-[10px] text-zinc-400">内置</span>
          )}
          {template.name}
        </span>
        <ChevronRight className="size-3 shrink-0 text-zinc-400" />
      </button>

      <div className="ml-1 flex shrink-0 items-center opacity-0 transition group-hover:opacity-100">
        {!template.isBuiltin ? (
          <>
            <button
              type="button"
              title="编辑"
              onClick={handleStartEdit}
              className="flex size-5 items-center justify-center rounded text-zinc-400 transition hover:bg-zinc-200 hover:text-zinc-600"
            >
              <Pencil className="size-3" />
            </button>
            <button
              type="button"
              title="删除"
              onClick={(e) => { e.stopPropagation(); setShowDeleteConfirm(true) }}
              className="flex size-5 items-center justify-center rounded text-zinc-400 transition hover:bg-red-100 hover:text-red-600"
            >
              <Trash2 className="size-3" />
            </button>
          </>
        ) : null}
      </div>

      {showDeleteConfirm && (
        <div
          className="absolute right-8 top-1/2 z-20 -translate-y-1/2 flex items-center gap-1 rounded border border-zinc-200 bg-white px-2 py-1 shadow-md"
          onClick={(e) => e.stopPropagation()}
        >
          <span className="text-xs text-zinc-600">删除?</span>
          <button
            type="button"
            onClick={() => { onDelete(template.id); setShowDeleteConfirm(false) }}
            className="rounded px-1.5 py-0.5 text-xs text-red-600 transition hover:bg-red-50"
          >
            确认
          </button>
          <button
            type="button"
            onClick={handleCancel}
            className="rounded px-1.5 py-0.5 text-xs text-zinc-500 transition hover:bg-zinc-100"
          >
            取消
          </button>
        </div>
      )}
    </div>
  )
}

/* ──── ConfigPanel ──── */

interface ConfigPanelProps {
  builtinTemplates: PromptTemplate[]
  onPickPrompt: (prompt: string) => void
  docId?: string
  fileType?: string
}

export function ConfigPanel({ builtinTemplates, onPickPrompt, docId, fileType }: ConfigPanelProps) {
  const [customTemplates, setCustomTemplates] = useState<PromptTemplate[]>(() => {
    try {
      const raw = localStorage.getItem(CUSTOM_PROMPTS_KEY)
      return raw ? JSON.parse(raw) : []
    } catch {
      return []
    }
  })

  const [skills, setSkills] = useState<SkillItem[]>(() => {
    try {
      const raw = localStorage.getItem(SKILLS_KEY)
      if (raw) return JSON.parse(raw)
    } catch { /* ignore */ }
    return fallbackSkillItems(builtinTemplates)
  })

  const [adding, setAdding] = useState(false)
  const [newName, setNewName] = useState('')
  const [newPrompt, setNewPrompt] = useState('')

  useEffect(() => {
    localStorage.setItem(CUSTOM_PROMPTS_KEY, JSON.stringify(customTemplates))
  }, [customTemplates])

  useEffect(() => {
    localStorage.setItem(SKILLS_KEY, JSON.stringify(skills))
  }, [skills])

  useEffect(() => {
    let cancelled = false
    async function loadRegistrySkills() {
      try {
        const registrySkills = await listSkills({
          source: 'registry',
          agentType: 'general',
          docId,
          fileType,
        })
        if (cancelled || registrySkills.length === 0) return
        setSkills((prev) => mergeRegistrySkills(registrySkills, prev))
      } catch {
        if (!cancelled) {
          setSkills((prev) => (prev.length > 0 ? prev : fallbackSkillItems(builtinTemplates)))
        }
      }
    }
    loadRegistrySkills()
    return () => {
      cancelled = true
    }
  }, [builtinTemplates, docId, fileType])

  const allTemplates = [...builtinTemplates, ...customTemplates]

  const handleUseTemplate = (tpl: PromptTemplate) => {
    onPickPrompt(tpl.prompt)
  }

  const handleSaveTemplate = (id: string, name: string, prompt: string) => {
    setCustomTemplates((prev) =>
      prev.map((t) => (t.id === id ? { ...t, name, prompt } : t))
    )
  }

  const handleDeleteTemplate = (id: string) => {
    setCustomTemplates((prev) => prev.filter((t) => t.id !== id))
  }

  const handleAddTemplate = () => {
    const trimmedName = newName.trim()
    const trimmedPrompt = newPrompt.trim()
    if (!trimmedName || !trimmedPrompt) return

    const newTpl: PromptTemplate = {
      id: crypto.randomUUID(),
      name: trimmedName,
      prompt: trimmedPrompt,
      isBuiltin: false,
    }
    setCustomTemplates((prev) => [newTpl, ...prev])
    setNewName('')
    setNewPrompt('')
    setAdding(false)
  }

  const handleToggleSkill = (name: string) => {
    setSkills((prev) =>
      prev.map((s) => {
        if (s.name !== name) return s
        const newEnabled = !s.enabled
        // 异步通知后端
        updateSkill(name, newEnabled).catch(() => {
          // 后端更新失败时静默回退
        })
        return { ...s, enabled: newEnabled }
      })
    )
  }

  // Phase 4: 删除自定义 Skill
  const handleDeleteSkill = async (name: string) => {
    if (!confirm(`确定要删除 Skill "${name}" 吗？`)) return
    try {
      await deleteSkill(name)
      const registrySkills = await listSkills({ source: 'registry' })
      setSkills((prev) => mergeRegistrySkills(registrySkills, prev))
    } catch (err) {
      alert(err instanceof Error ? err.message : '删除失败')
    }
  }

  // 手动刷新 Skill 列表（AI 创建 Skill 后使用）
  const [refreshingSkills, setRefreshingSkills] = useState(false)
  const handleRefreshSkills = async () => {
    setRefreshingSkills(true)
    try {
      const registrySkills = await listSkills({ source: 'registry', agentType: 'general', docId, fileType })
      if (registrySkills.length > 0) {
        setSkills((prev) => mergeRegistrySkills(registrySkills, prev))
      }
    } catch {
      // 静默失败
    } finally {
      setRefreshingSkills(false)
    }
  }

  /* ──── MCP 服务器状态 ──── */

  const [mcpServers, setMcpServers] = useState<MCPServerInfo[]>([])
  const [mcpLoading, setMcpLoading] = useState(false)
  const [mcpError, setMcpError] = useState('')
  const [showAddMcp, setShowAddMcp] = useState(false)
  const [testingServer, setTestingServer] = useState<string | null>(null)

  // MCP 添加模式：json（粘贴 JSON）或 form（手动填写）
  const [mcpAddMode, setMcpAddMode] = useState<'json' | 'form'>('json')
  const [mcpJsonInput, setMcpJsonInput] = useState('')
  const [mcpJsonError, setMcpJsonError] = useState('')

  // MCP 添加/编辑表单（手动模式）
  const [mcpForm, setMcpForm] = useState({
    name: '',
    transport: 'stdio',
    command: '',
    args: '',
    env: '',
  })

  const loadMcpServers = useCallback(async () => {
    setMcpLoading(true)
    setMcpError('')
    try {
      const result = await listMCPServers()
      setMcpServers(result.servers ?? [])
    } catch (err) {
      setMcpError(err instanceof Error ? err.message : '加载 MCP 服务器失败')
      setMcpServers([])
    } finally {
      setMcpLoading(false)
    }
  }, [])

  useEffect(() => {
    const timer = window.setTimeout(() => void loadMcpServers(), 0)
    return () => window.clearTimeout(timer)
  }, [loadMcpServers])

  /** 从标准 MCP JSON 配置批量导入服务器 */
  const handleAddMcpFromJson = async () => {
    setMcpJsonError('')
    let parsed: unknown
    try {
      parsed = JSON.parse(mcpJsonInput.trim())
    } catch {
      setMcpJsonError('JSON 格式无效，请检查语法')
      return
    }

    // 支持 {"mcpServers": {...}} 包装格式，也支持直接 {...} 单个服务器
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      setMcpJsonError('JSON 顶层必须是对象')
      return
    }
    const parsedRecord = parsed as Record<string, unknown>
    const wrapped = parsedRecord.mcpServers
    const serversMap = (
      wrapped && typeof wrapped === 'object' && !Array.isArray(wrapped)
        ? wrapped
        : (typeof parsedRecord.command === 'string' || Array.isArray(parsedRecord.args))
          ? { '': parsedRecord }
          : parsedRecord
    ) as Record<string, Record<string, unknown>>

    if (!serversMap || typeof serversMap !== 'object' || Array.isArray(serversMap)) {
      setMcpJsonError('JSON 格式不正确，需要 {"mcpServers": {"名称": {...}}} 或直接粘贴单个服务器配置')
      return
    }

    const entries = Object.entries(serversMap).filter(
      ([, cfg]) => cfg && typeof cfg === 'object' && !Array.isArray(cfg)
    )
    if (entries.length === 0) {
      setMcpJsonError('未找到有效的服务器配置')
      return
    }

    let successCount = 0
    const errors: string[] = []
    for (const [key, cfg] of entries) {
      const name = (cfg.name as string) || key || `mcp_${Date.now()}`
      const command = cfg.command as string | undefined
      if (!command) {
        errors.push(`"${name}": 缺少 command 字段`)
        continue
      }
      try {
        await addMCPServer({
          name,
          transport: (cfg.transport as string) || 'stdio',
          command,
          args: Array.isArray(cfg.args) ? cfg.args.map(String) : [],
          env: Array.isArray(cfg.env) ? cfg.env.map(String) : [],
          endpoint: (cfg.endpoint as string) || '',
          allowed_agents: Array.isArray(cfg.allowed_agents)
            ? cfg.allowed_agents.map(String)
            : undefined,
          trusted: typeof cfg.trusted === 'boolean' ? cfg.trusted : false,
        })
        successCount++
      } catch (err) {
        errors.push(`"${name}": ${err instanceof Error ? err.message : '添加失败'}`)
      }
    }

    if (successCount > 0) {
      setShowAddMcp(false)
      setMcpJsonInput('')
      await loadMcpServers()
      if (errors.length > 0) {
        alert(`成功导入 ${successCount} 个，失败 ${errors.length} 个：\n${errors.join('\n')}`)
      }
    } else {
      setMcpJsonError(errors.join('\n') || '没有成功导入任何服务器')
    }
  }

  const handleAddMcpServer = async () => {
    const name = mcpForm.name.trim()
    const command = mcpForm.command.trim()
    if (!name || !command) return
    try {
      await addMCPServer({
        name,
        transport: mcpForm.transport,
        command,
        args: mcpForm.args.split(',').map(s => s.trim()).filter(Boolean),
        env: mcpForm.env.split(',').map(s => s.trim()).filter(Boolean),
      })
      setShowAddMcp(false)
      setMcpForm({ name: '', transport: 'stdio', command: '', args: '', env: '' })
      await loadMcpServers()
    } catch (err) {
      alert(err instanceof Error ? err.message : '添加失败')
    }
  }

  const handleDeleteMcpServer = async (name: string) => {
    if (!confirm(`确定要删除 MCP 服务器 "${name}" 吗？`)) return
    try {
      await deleteMCPServer(name)
      await loadMcpServers()
    } catch (err) {
      alert(err instanceof Error ? err.message : '删除失败')
    }
  }

  const handleTestMcpServer = async (name: string) => {
    const server = mcpServers.find(s => s.name === name)
    if (!server) return
    setTestingServer(name)
    try {
      const result = await testMCPServer({
        transport: server.transport,
        command: server.command,
        args: server.args,
        env: server.env,
      })
      alert(
        `连接成功！\n` +
        `工具数量: ${result.tool_count}\n` +
        `工具列表: ${result.tools.map(t => t.name).join(', ') || '无'}`
      )
    } catch (err) {
      alert(`连接失败: ${err instanceof Error ? err.message : '未知错误'}`)
    } finally {
      setTestingServer(null)
    }
  }

  return (
    <div className="space-y-1 px-4">
      {/* Prompt 模板 */}
      <CollapsibleSection title="Prompt 模板" icon={FileText}>
        {allTemplates.map((tpl) => (
          <PromptItem
            key={tpl.id}
            template={tpl}
            onUse={handleUseTemplate}
            onSave={handleSaveTemplate}
            onDelete={handleDeleteTemplate}
          />
        ))}

        {adding ? (
          <div className="rounded border border-zinc-200 bg-zinc-50 p-2">
            <input
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="模板名称"
              className="mb-1.5 w-full rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
              autoFocus
            />
            <textarea
              value={newPrompt}
              onChange={(e) => setNewPrompt(e.target.value)}
              placeholder="Prompt 内容"
              rows={3}
              className="mb-2 w-full resize-none rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
            />
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={handleAddTemplate}
                disabled={!newName.trim() || !newPrompt.trim()}
                className="flex items-center gap-1 rounded bg-zinc-800 px-2.5 py-1 text-xs text-white transition hover:bg-zinc-700 disabled:bg-zinc-300"
              >
                <Check className="size-3" /> 添加
              </button>
              <button
                type="button"
                onClick={() => { setAdding(false); setNewName(''); setNewPrompt('') }}
                className="flex items-center gap-1 rounded px-2.5 py-1 text-xs text-zinc-500 transition hover:bg-zinc-100"
              >
                <X className="size-3" /> 取消
              </button>
            </div>
          </div>
        ) : (
          <button
            type="button"
            onClick={() => setAdding(true)}
            className="flex w-full items-center gap-1 rounded px-2 py-1.5 text-sm text-zinc-400 transition hover:bg-zinc-100 hover:text-zinc-600"
          >
            <Plus className="size-3.5" />
            <span>自定义模板</span>
          </button>
        )}
      </CollapsibleSection>

      {/* Skill 管理 */}
      <CollapsibleSection
        title="Skill"
        icon={Puzzle}
        defaultOpen={false}
        action={
          <button
            type="button"
            onClick={(e) => { e.stopPropagation(); handleRefreshSkills() }}
            title="刷新 Skill 列表"
            className="flex size-5 items-center justify-center rounded text-zinc-400 transition hover:bg-zinc-200 hover:text-zinc-600"
          >
            <RefreshCw className={`size-3 ${refreshingSkills ? 'animate-spin' : ''}`} />
          </button>
        }
      >
        {skills.map((skill) => (
          <div
            key={skill.name}
            title={skill.description}
            className="flex cursor-pointer items-center justify-between rounded px-2 py-1.5 text-sm text-zinc-600 transition hover:bg-zinc-100"
          >
            <span className="flex items-center gap-1.5 truncate">
              {skill.isBuiltin && (
                <span className="shrink-0 rounded bg-zinc-200 px-1 text-[10px] text-zinc-500">内置</span>
              )}
              <span className="truncate">{skill.displayName || skill.name}</span>
            </span>
            <div className="flex items-center gap-1">
              <input
                type="checkbox"
                checked={skill.enabled}
                onChange={() => handleToggleSkill(skill.name)}
                className="size-3.5 rounded border-zinc-300 accent-zinc-800"
              />
              {!skill.isBuiltin && (
                <button
                  type="button"
                  title="删除"
                  onClick={() => handleDeleteSkill(skill.name)}
                  className="flex size-5 items-center justify-center rounded text-zinc-400 transition hover:bg-red-100 hover:text-red-600"
                >
                  <Trash2 className="size-3" />
                </button>
              )}
            </div>
          </div>
        ))}
      </CollapsibleSection>

      {/* MCP 连接器 */}
      <CollapsibleSection title="MCP 连接器" icon={Cable} defaultOpen={false}>
        {mcpLoading ? (
          <div className="flex items-center gap-2 rounded px-2 py-2 text-sm text-zinc-400">
            <Loader2 className="size-3.5 animate-spin" />
            <span>加载中...</span>
          </div>
        ) : mcpError ? (
          <div className="rounded px-2 py-1.5 text-sm text-red-500">
            <span>{mcpError}</span>
            <button
              type="button"
              onClick={loadMcpServers}
              className="ml-2 text-zinc-400 hover:text-zinc-600"
            >
              <RefreshCw className="size-3 inline" />
            </button>
          </div>
        ) : mcpServers.length === 0 ? (
          <div className="rounded px-2 py-1.5 text-sm text-zinc-400">
            <span>暂无配置的 MCP 连接器</span>
          </div>
        ) : (
          mcpServers.map((server) => (
            <div
              key={server.name}
              className="group flex items-center justify-between rounded px-2 py-1.5 text-sm transition hover:bg-zinc-100"
            >
              <div className="flex items-center gap-2 min-w-0">
                <span
                  className={`size-2 shrink-0 rounded-full ${server.connected ? 'bg-emerald-500' : 'bg-zinc-300'}`}
                  title={server.connected ? '已连接' : '未连接'}
                />
                <span className="truncate text-zinc-600" title={server.command}>
                  {server.name}
                </span>
                {server.connected && (
                  <span title="已连接">
                    <Wifi className="size-3 text-emerald-500" />
                  </span>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition group-hover:opacity-100">
                <button
                  type="button"
                  title="测试连接"
                  onClick={() => handleTestMcpServer(server.name)}
                  disabled={testingServer === server.name}
                  className="flex size-5 items-center justify-center rounded text-zinc-400 transition hover:bg-zinc-200 hover:text-emerald-600"
                >
                  {testingServer === server.name ? (
                    <Loader2 className="size-3 animate-spin" />
                  ) : (
                    <Play className="size-3" />
                  )}
                </button>
                <button
                  type="button"
                  title="删除"
                  onClick={() => handleDeleteMcpServer(server.name)}
                  className="flex size-5 items-center justify-center rounded text-zinc-400 transition hover:bg-red-100 hover:text-red-600"
                >
                  <Trash2 className="size-3" />
                </button>
              </div>
            </div>
          ))
        )}

        {/* 添加 MCP 服务器 —— JSON 粘贴 / 手动填写 双模式 */}
        {showAddMcp ? (
          <div className="rounded border border-zinc-200 bg-zinc-50 p-2 mt-1">
            {/* 模式切换标签 */}
            <div className="mb-2 flex rounded bg-zinc-200 p-0.5">
              <button
                type="button"
                onClick={() => { setMcpAddMode('json'); setMcpJsonError('') }}
                className={`flex flex-1 items-center justify-center gap-1 rounded px-2 py-1 text-xs transition ${
                  mcpAddMode === 'json' ? 'bg-white text-zinc-800 shadow-sm' : 'text-zinc-500 hover:text-zinc-700'
                }`}
              >
                <Braces className="size-3" /> 粘贴 JSON
              </button>
              <button
                type="button"
                onClick={() => setMcpAddMode('form')}
                className={`flex flex-1 items-center justify-center gap-1 rounded px-2 py-1 text-xs transition ${
                  mcpAddMode === 'form' ? 'bg-white text-zinc-800 shadow-sm' : 'text-zinc-500 hover:text-zinc-700'
                }`}
              >
                <List className="size-3" /> 手动填写
              </button>
            </div>

            {/* JSON 粘贴模式 */}
            {mcpAddMode === 'json' ? (
              <>
                <textarea
                  value={mcpJsonInput}
                  onChange={(e) => { setMcpJsonInput(e.target.value); setMcpJsonError('') }}
                  placeholder={`粘贴 MCP 服务器配置，支持两种格式：

1. 标准 mcpServers 格式：
{"mcpServers": {
  "bilibili-search": {
    "command": "npx",
    "args": ["bilibili-mcp-js"]
  }
}}

2. 直接粘贴单个服务器：
{"command": "npx", "args": ["-y", "@server/name"]}`}
                  rows={6}
                  className="mb-1.5 w-full resize-none rounded border border-zinc-200 px-2 py-1.5 text-sm font-mono outline-none focus:border-zinc-400"
                  autoFocus
                  spellCheck={false}
                />
                {mcpJsonError && (
                  <p className="mb-1.5 text-xs text-red-500">{mcpJsonError}</p>
                )}
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    onClick={handleAddMcpFromJson}
                    disabled={!mcpJsonInput.trim()}
                    className="flex items-center gap-1 rounded bg-zinc-800 px-2.5 py-1 text-xs text-white transition hover:bg-zinc-700 disabled:bg-zinc-300"
                  >
                    <Check className="size-3" /> 导入
                  </button>
                  <button
                    type="button"
                    onClick={() => { setShowAddMcp(false); setMcpJsonInput(''); setMcpJsonError('') }}
                    className="flex items-center gap-1 rounded px-2.5 py-1 text-xs text-zinc-500 transition hover:bg-zinc-100"
                  >
                    <X className="size-3" /> 取消
                  </button>
                </div>
              </>
            ) : (
              /* 手动填写模式 */
              <>
                <input
                  value={mcpForm.name}
                  onChange={(e) => setMcpForm((f) => ({ ...f, name: e.target.value }))}
                  placeholder="服务器名称（如 filesystem）"
                  className="mb-1.5 w-full rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
                  autoFocus
                />
                <select
                  value={mcpForm.transport}
                  onChange={(e) => setMcpForm((f) => ({ ...f, transport: e.target.value }))}
                  className="mb-1.5 w-full rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
                >
                  <option value="stdio">stdio（命令行）</option>
                  <option value="streamable_http">HTTP</option>
                </select>
                <input
                  value={mcpForm.command}
                  onChange={(e) => setMcpForm((f) => ({ ...f, command: e.target.value }))}
                  placeholder="命令（如 npx -y @modelcontextprotocol/server-filesystem）"
                  className="mb-1.5 w-full rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
                />
                <input
                  value={mcpForm.args}
                  onChange={(e) => setMcpForm((f) => ({ ...f, args: e.target.value }))}
                  placeholder="参数（逗号分隔，如 /path/to/dir）"
                  className="mb-1.5 w-full rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
                />
                <input
                  value={mcpForm.env}
                  onChange={(e) => setMcpForm((f) => ({ ...f, env: e.target.value }))}
                  placeholder="环境变量名（逗号分隔，如 API_KEY）"
                  className="mb-2 w-full rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
                />
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    onClick={handleAddMcpServer}
                    disabled={!mcpForm.name.trim() || !mcpForm.command.trim()}
                    className="flex items-center gap-1 rounded bg-zinc-800 px-2.5 py-1 text-xs text-white transition hover:bg-zinc-700 disabled:bg-zinc-300"
                  >
                    <Check className="size-3" /> 添加
                  </button>
                  <button
                    type="button"
                    onClick={() => { setShowAddMcp(false); setMcpForm({ name: '', transport: 'stdio', command: '', args: '', env: '' }) }}
                    className="flex items-center gap-1 rounded px-2.5 py-1 text-xs text-zinc-500 transition hover:bg-zinc-100"
                  >
                    <X className="size-3" /> 取消
                  </button>
                </div>
              </>
            )}
          </div>
        ) : (
          <button
            type="button"
            onClick={() => setShowAddMcp(true)}
            className="mt-1 flex w-full items-center gap-1 rounded px-2 py-1.5 text-sm text-zinc-400 transition hover:bg-zinc-100 hover:text-zinc-600"
          >
            <Plus className="size-3.5" />
            <span>添加连接器</span>
          </button>
        )}
      </CollapsibleSection>
    </div>
  )
}
