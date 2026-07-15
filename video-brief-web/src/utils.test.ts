import { describe, expect, it } from 'vitest'
import { formatBytes, formatTime } from './utils'

describe('display utilities', () => {
  it('formats timeline milliseconds', () => {
    expect(formatTime(3_661_000)).toBe('01:01:01')
  })

  it('formats file sizes', () => {
    expect(formatBytes(5 * 1024 * 1024)).toBe('5.0 MB')
  })
})
