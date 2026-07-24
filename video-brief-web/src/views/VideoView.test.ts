// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import VideoView from './VideoView.vue'
import { api } from '../api'

const route = { params: { id: '7' }, query: { runId: '11' } }

vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({ replace: vi.fn() })
}))

vi.mock('../api', () => ({
  api: {
    video: vi.fn(),
    analysis: vi.fn(),
    context: vi.fn(),
    artifact: vi.fn(),
    createAnalysis: vi.fn(),
    retryAnalysis: vi.fn()
  },
  errorMessage: (cause: unknown) => cause instanceof Error ? cause.message : '请求失败'
}))

const video = {
  id: 7,
  fileName: 'fixture.mp4',
  fileMd5: '0123456789abcdef0123456789abcdef',
  fileSize: 128,
  status: 'PROCESSING',
  progress: 25
}

const processingRun = {
  runId: 11,
  status: 'PROCESSING',
  progress: 25,
  modelCallCount: 0,
  reusedCallCount: 0,
  replanCount: 0,
  maxReplans: 1
}

function wrapper() {
  return mount(VideoView, {
    global: { stubs: { RouterLink: true } }
  })
}

describe('VideoView polling lifecycle', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    vi.mocked(api.analysis).mockResolvedValue(processingRun as never)
    vi.mocked(api.context).mockResolvedValue([])
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('does not overlap a slow request and schedules the next poll only after completion', async () => {
    let complete!: (value: typeof processingRun) => void
    vi.mocked(api.video).mockResolvedValue(video as never)
    vi.mocked(api.analysis)
      .mockImplementationOnce(() => new Promise((resolve) => { complete = resolve }) as never)
      .mockResolvedValue(processingRun as never)
    const component = wrapper()
    await flushPromises()

    await vi.advanceTimersByTimeAsync(10_000)
    expect(api.analysis).toHaveBeenCalledTimes(1)

    complete(processingRun)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(1_999)
    expect(api.analysis).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    await flushPromises()
    expect(api.analysis).toHaveBeenCalledTimes(2)
    expect(api.video).toHaveBeenCalledTimes(1)
    component.unmount()
  })

  it('aborts an in-flight request and stops all polling after unmount', async () => {
    let requestSignal: AbortSignal | undefined
    vi.mocked(api.video).mockResolvedValue(video as never)
    vi.mocked(api.analysis).mockImplementation((_videoId, _runId, signal) => {
      requestSignal = signal
      return new Promise(() => undefined) as never
    })
    const component = wrapper()
    await flushPromises()

    component.unmount()
    expect(requestSignal?.aborted).toBe(true)
    await vi.advanceTimersByTimeAsync(30_000)
    expect(api.video).toHaveBeenCalledTimes(1)
    expect(api.analysis).toHaveBeenCalledTimes(1)
  })

  it('does not schedule another request after a terminal run', async () => {
    vi.mocked(api.video).mockResolvedValue(video as never)
    vi.mocked(api.analysis).mockResolvedValue({ ...processingRun, status: 'SUCCESS', progress: 100 } as never)
    vi.mocked(api.artifact).mockResolvedValue({
      schemaVersion: '1', overview: '', keyPoints: [], chapters: [],
      quality: { status: 'PASSED', issues: [], replanRounds: 0 }
    } as never)
    const component = wrapper()
    await flushPromises()

    await vi.advanceTimersByTimeAsync(30_000)
    expect(api.video).toHaveBeenCalledTimes(1)
    component.unmount()
  })
})
