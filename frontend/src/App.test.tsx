import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  approvePermission: vi.fn(),
  attachDocumentToConversation: vi.fn(),
  chatWithDocument: vi.fn(),
  denyPermission: vi.fn(),
  getDocument: vi.fn(),
  getDocumentTask: vi.fn(),
  listDocuments: vi.fn(),
  listMCPServers: vi.fn(),
  listModels: vi.fn(),
  listSkills: vi.fn(),
  normalizeTaskStatus: vi.fn(),
  registerCustomModel: vi.fn(),
  streamChat: vi.fn(),
  streamChatWithDocument: vi.fn(),
  uploadDocument: vi.fn(),
  uploadMedia: vi.fn(),
  addMCPServer: vi.fn(),
  deleteMCPServer: vi.fn(),
  testMCPServer: vi.fn(),
  updateSkill: vi.fn(),
  deleteSkill: vi.fn(),
}))

vi.mock('./api/docflow', () => ({
  ...api,
  ApiError: class ApiError extends Error {
    status: number
    detail: unknown

    constructor(message: string, status: number, detail?: unknown) {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.detail = detail
    }
  },
  normalizeTaskStatus: api.normalizeTaskStatus,
}))

vi.mock('./components/sidebar', () => ({
  ConfigPanel: () => null,
  ConversationList: () => null,
}))

import App from './App'

const readyDoc = {
  doc_id: 'doc-1',
  title: 'seed',
  original_filename: 'seed.pdf',
  file_type: 'pdf',
  status: 'ready' as const,
  chunk_count: 3,
  created_at: '2026-06-17T00:00:00Z',
  updated_at: '2026-06-17T00:00:00Z',
}

function chatResponse(convId: string) {
  return {
    conv_id: convId,
    response: 'ok',
    agent_type: 'general',
    latency_ms: 1,
    sources: [],
    tool_traces: [],
    trace_summary: undefined,
  }
}

function stubRandomIds(ids: string[]) {
  vi.stubGlobal('crypto', {
    randomUUID: vi.fn(() => ids.shift() ?? 'fallback-id'),
  })
}

function composer(container: HTMLElement): HTMLTextAreaElement {
  const textarea = container.querySelector('form textarea')
  if (!(textarea instanceof HTMLTextAreaElement)) {
    throw new Error('composer textarea not found')
  }
  return textarea
}

function submitButton(container: HTMLElement): HTMLButtonElement {
  const button = container.querySelector('button[type="submit"]')
  if (!(button instanceof HTMLButtonElement)) {
    throw new Error('submit button not found')
  }
  return button
}

function genericChatArgs() {
  if (api.streamChat.mock.calls.length > 0) {
    return api.streamChat.mock.calls.at(-1)?.[0] as Record<string, unknown>
  }
  if (api.chatWithDocument.mock.calls.length > 0) {
    return api.chatWithDocument.mock.calls.at(-1)?.[0] as Record<string, unknown>
  }
  return null
}

describe('App conversation document binding', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    api.listModels.mockResolvedValue({ models: [], default: null })
    api.listSkills.mockResolvedValue([])
    api.listMCPServers.mockResolvedValue({ mcp_enabled: false, servers: [], total: 0 })
    api.attachDocumentToConversation.mockResolvedValue(readyDoc)
    api.chatWithDocument.mockResolvedValue(chatResponse('conv-new'))
    api.streamChat.mockImplementation(async (args: { convId?: string }, onEvent: (event: unknown) => void) => {
      onEvent({ type: 'done', conv_id: args.convId, content: 'ok', agent_type: 'general', latency_ms: 1 })
    })
    api.streamChatWithDocument.mockImplementation(async (args: { convId?: string }, onEvent: (event: unknown) => void) => {
      onEvent({ type: 'done', conv_id: args.convId, content: 'ok', agent_type: 'general', latency_ms: 1 })
    })
    api.normalizeTaskStatus.mockImplementation((task: { status: string }) => task.status)
  })

  it('keeps restored user-scope documents out of a new conversation until selected', async () => {
    stubRandomIds(['conv-new', 'user-message', 'assistant-message'])
    api.listDocuments.mockResolvedValue([readyDoc])

    const { container } = render(<App />)
    await waitFor(() => {
      expect(api.listDocuments).toHaveBeenCalledWith({ scope: 'user' })
    })
    expect(screen.queryByText('seed.pdf')).not.toBeInTheDocument()

    await userEvent.type(composer(container), 'summarize')
    await userEvent.click(submitButton(container))

    await waitFor(() => {
      expect(genericChatArgs()).toEqual(expect.objectContaining({ convId: 'conv-new' }))
    })
    expect(api.attachDocumentToConversation).not.toHaveBeenCalled()
    expect(api.streamChatWithDocument).not.toHaveBeenCalled()
  })

  it('reuses the generated conversation id after upload starts without an active conversation', async () => {
    stubRandomIds(['upload-row', 'conv-upload', 'user-message', 'assistant-message'])
    api.listDocuments.mockResolvedValue([])
    api.uploadDocument.mockResolvedValue({
      doc_id: 'uploaded-doc',
      task_id: 'task-1',
      status: 'queued',
      title: 'uploaded',
      file_type: 'pdf',
    })
    api.chatWithDocument.mockResolvedValue(chatResponse('conv-upload'))

    const { container } = render(<App />)
    const input = container.querySelector('input[type="file"]')
    if (!(input instanceof HTMLInputElement)) {
      throw new Error('document input not found')
    }

    await userEvent.upload(input, new File(['demo'], 'upload.pdf', { type: 'application/pdf' }))

    await waitFor(() => {
      expect(api.uploadDocument).toHaveBeenCalledWith(expect.any(File), { convId: 'conv-upload' })
    })

    await userEvent.type(composer(container), 'continue')
    await userEvent.click(submitButton(container))

    await waitFor(() => {
      expect(genericChatArgs()).toEqual(expect.objectContaining({ convId: 'conv-upload' }))
    })
  })
})
