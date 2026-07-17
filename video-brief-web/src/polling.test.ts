import { describe, expect, it } from 'vitest'
import { isTerminalStatus, nextPollDelay, shouldLoadContext } from './polling'

describe('analysis polling policy', () => {
  it('stops only at terminal statuses', () => {
    expect(isTerminalStatus('SUCCESS')).toBe(true)
    expect(isTerminalStatus('FAILED')).toBe(true)
    expect(isTerminalStatus('PROCESSING')).toBe(false)
  })

  it('loads context on first version, version changes, or manual refresh', () => {
    expect(shouldLoadContext('ctx-1', undefined, false)).toBe(true)
    expect(shouldLoadContext('ctx-1', 'ctx-1', false)).toBe(false)
    expect(shouldLoadContext('ctx-2', 'ctx-1', false)).toBe(true)
    expect(shouldLoadContext('ctx-1', 'ctx-1', true)).toBe(true)
    expect(shouldLoadContext(undefined, 'ctx-1', true)).toBe(false)
  })

  it('uses a bounded backoff after errors', () => {
    expect(nextPollDelay(0)).toBe(2_000)
    expect(nextPollDelay(1, () => 0)).toBe(500)
    expect(nextPollDelay(20, () => 1)).toBe(30_000)
  })
})
