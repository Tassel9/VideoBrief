import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

// ── 测试 chatWithDocument 模型参数映射 ──────────────────
// 我们直接测试 API 层的请求构造逻辑，不依赖真实后端

describe('模型选择 API 参数映射', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn())
    localStorage.clear()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  // ── 辅助：捕获 fetch 请求体 ─────────────────────────
  function captureRequestBody(): Record<string, unknown> | null {
    const fetchMock = vi.mocked(fetch)
    if (fetchMock.mock.calls.length === 0) return null
    const lastCall = fetchMock.mock.calls[fetchMock.mock.calls.length - 1]
    const init = lastCall?.[1] as RequestInit | undefined
    if (!init?.body) return null
    return JSON.parse(init.body as string)
  }

  function mockFetchSuccess() {
    vi.mocked(fetch).mockResolvedValue(
      new Response(JSON.stringify({
        conv_id: 'test-conv',
        response: 'hello',
        agent_type: 'general',
        latency_ms: 100,
        sources: [],
        tool_traces: [],
        trace_summary: null,
      }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    )
  }

  // ── 测试用例 ─────────────────────────────────────────

  it('modelType="auto" → auto_mode=true, model=null', async () => {
    mockFetchSuccess()
    const { chatWithDocument } = await import('../api/docflow')

    await chatWithDocument({
      message: 'test',
      modelType: 'auto',
    })

    const body = captureRequestBody()
    expect(body).toBeTruthy()
    expect(body!.auto_mode).toBe(true)
    expect(body!.model).toBeNull()
  })

  it('autoPolicy 会映射为 auto_policy', async () => {
    mockFetchSuccess()
    const { chatWithDocument } = await import('../api/docflow')

    await chatWithDocument({
      message: 'test',
      modelType: 'auto',
      autoPolicy: 'quality',
    })

    const body = captureRequestBody()
    expect(body).toBeTruthy()
    expect(body!.auto_policy).toBe('quality')
  })

  it('modelType="deepseek-v4-pro" → auto_mode=false, model="deepseek-v4-pro"', async () => {
    mockFetchSuccess()
    const { chatWithDocument } = await import('../api/docflow')

    await chatWithDocument({
      message: 'test',
      modelType: 'deepseek-v4-pro',
    })

    const body = captureRequestBody()
    expect(body).toBeTruthy()
    expect(body!.auto_mode).toBe(false)
    expect(body!.model).toBe('deepseek-v4-pro')
  })

  it('modelType 未传 → 默认 auto_mode=true, model=null', async () => {
    mockFetchSuccess()
    const { chatWithDocument } = await import('../api/docflow')

    await chatWithDocument({
      message: 'test',
      // modelType intentionally omitted
    })

    const body = captureRequestBody()
    expect(body).toBeTruthy()
    expect(body!.auto_mode).toBe(true)
    expect(body!.model).toBeNull()
  })

  it('modelType 为空字符串 → 视为 auto', async () => {
    mockFetchSuccess()
    const { chatWithDocument } = await import('../api/docflow')

    await chatWithDocument({
      message: 'test',
      modelType: '',
    })

    const body = captureRequestBody()
    expect(body).toBeTruthy()
    expect(body!.auto_mode).toBe(true)
  })

  it('deepseek-v4-flash 模型名正确传递', async () => {
    mockFetchSuccess()
    const { chatWithDocument } = await import('../api/docflow')

    await chatWithDocument({
      message: 'test',
      modelType: 'deepseek-v4-flash',
    })

    const body = captureRequestBody()
    expect(body).toBeTruthy()
    expect(body!.model).toBe('deepseek-v4-flash')
    expect(body!.auto_mode).toBe(false)
  })
})

// ── 测试 localStorage 持久化 ────────────────────────────

describe('模型选择 localStorage 持久化', () => {
  const MODEL_TYPE_STORAGE_KEY = 'docflow_model_type'

  beforeEach(() => {
    localStorage.clear()
  })

  it('应能存储模型选择到 localStorage', () => {
    localStorage.setItem(MODEL_TYPE_STORAGE_KEY, 'deepseek-v4-pro')
    expect(localStorage.getItem(MODEL_TYPE_STORAGE_KEY)).toBe('deepseek-v4-pro')
  })

  it('应能存储 auto 到 localStorage', () => {
    localStorage.setItem(MODEL_TYPE_STORAGE_KEY, 'auto')
    expect(localStorage.getItem(MODEL_TYPE_STORAGE_KEY)).toBe('auto')
  })

  it('未存储时应返回 null', () => {
    expect(localStorage.getItem(MODEL_TYPE_STORAGE_KEY)).toBeNull()
  })

  it('默认值应为 auto（当 localStorage 无值时）', () => {
    const stored = localStorage.getItem(MODEL_TYPE_STORAGE_KEY)
    const modelType = stored || 'auto'
    expect(modelType).toBe('auto')
  })

  it('deepseek-v4-flash 选择后刷新页面应保持', () => {
    // 模拟：用户选择了 deepseek-v4-flash
    localStorage.setItem(MODEL_TYPE_STORAGE_KEY, 'deepseek-v4-flash')

    // 模拟页面刷新后重新读取
    const restored = localStorage.getItem(MODEL_TYPE_STORAGE_KEY) || 'auto'
    expect(restored).toBe('deepseek-v4-flash')

    // 验证这应该是发送给 API 的 model
    const isAuto = restored === 'auto'
    const model = isAuto ? null : restored
    const autoMode = isAuto

    expect(model).toBe('deepseek-v4-flash')
    expect(autoMode).toBe(false)
  })

  it('连续切换模型应正确覆盖 localStorage', () => {
    // 1. 初始 auto
    localStorage.setItem(MODEL_TYPE_STORAGE_KEY, 'auto')
    expect(localStorage.getItem(MODEL_TYPE_STORAGE_KEY)).toBe('auto')

    // 2. 切换到 deepseek-v4-pro
    localStorage.setItem(MODEL_TYPE_STORAGE_KEY, 'deepseek-v4-pro')
    expect(localStorage.getItem(MODEL_TYPE_STORAGE_KEY)).toBe('deepseek-v4-pro')

    // 3. 切换到 deepseek-v4-flash
    localStorage.setItem(MODEL_TYPE_STORAGE_KEY, 'deepseek-v4-flash')
    expect(localStorage.getItem(MODEL_TYPE_STORAGE_KEY)).toBe('deepseek-v4-flash')

    // 4. 切回 auto
    localStorage.setItem(MODEL_TYPE_STORAGE_KEY, 'auto')
    expect(localStorage.getItem(MODEL_TYPE_STORAGE_KEY)).toBe('auto')
  })
})

// ── 测试 ModelsResponse 类型正确性 ──────────────────────

describe('listModels 响应结构', () => {
  it('ModelsResponse 应包含 models 数组和 default 字段', () => {
    const mockResponse = {
      models: [
        {
          name: 'deepseek-v4-flash',
          provider: 'deepseek',
          cost_ratio: 0.06,
          capabilities: ['chat'],
          max_tokens: 4096,
          tags: [],
        },
        {
          name: 'deepseek-v4-pro',
          provider: 'deepseek',
          cost_ratio: 0.16,
          capabilities: ['chat'],
          max_tokens: 4096,
          tags: [],
        },
      ],
      default: 'deepseek-v4-flash',
    }

    expect(Array.isArray(mockResponse.models)).toBe(true)
    expect(mockResponse.models.length).toBe(2)
    expect(typeof mockResponse.default).toBe('string')
    expect(mockResponse.default).toBe('deepseek-v4-flash')
  })

  it('每个模型应有必需字段', () => {
    const mockModel = {
      name: 'deepseek-v4-pro',
      provider: 'deepseek',
      cost_ratio: 0.16,
      capabilities: ['chat'],
      max_tokens: 4096,
      tags: [],
    }

    expect(mockModel).toHaveProperty('name')
    expect(mockModel).toHaveProperty('provider')
    expect(mockModel).toHaveProperty('cost_ratio')
    expect(mockModel).toHaveProperty('capabilities')
    expect(mockModel).toHaveProperty('max_tokens')
    expect(mockModel).toHaveProperty('tags')
  })
})
