import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

function sseResponse() {
  return new Response('event: done\ndata: {}\n\n', {
    status: 200,
    headers: { 'content-type': 'text/event-stream' },
  })
}

function lastFormData(): FormData {
  const fetchMock = vi.mocked(fetch)
  const init = fetchMock.mock.calls.at(-1)?.[1] as RequestInit | undefined
  if (!(init?.body instanceof FormData)) {
    throw new Error('request body is not FormData')
  }
  return init.body
}

describe('stream chat API model parameters', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(sseResponse()))
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('sends selected model parameters for generic streaming chat', async () => {
    const { streamChat } = await import('./docflow')

    await streamChat(
      {
        message: 'hello',
        convId: 'conv-1',
        modelType: 'cjb_v1',
        autoPolicy: 'quality',
        permissionLevel: 'readonly',
        webSearchEnabled: true,
      },
      vi.fn(),
    )

    const form = lastFormData()
    expect(form.get('model')).toBe('cjb_v1')
    expect(form.get('auto_mode')).toBe('false')
    expect(form.get('auto_policy')).toBe('quality')
    expect(form.get('permission_level')).toBe('readonly')
    expect(form.get('web_search_enabled')).toBe('true')
  })

  it('sends selected model parameters for document streaming chat', async () => {
    const { streamChatWithDocument } = await import('./docflow')

    await streamChatWithDocument(
      {
        message: 'summarize',
        docId: 'doc-1',
        convId: 'conv-1',
        modelType: 'cjb_v1',
        autoPolicy: 'quality',
        permissionLevel: 'readonly',
        webSearchEnabled: true,
      },
      vi.fn(),
    )

    const form = lastFormData()
    expect(form.get('doc_id')).toBe('doc-1')
    expect(form.get('model')).toBe('cjb_v1')
    expect(form.get('auto_mode')).toBe('false')
    expect(form.get('auto_policy')).toBe('quality')
    expect(form.get('permission_level')).toBe('readonly')
    expect(form.get('web_search_enabled')).toBe('true')
  })
})
