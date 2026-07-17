import { describe, expect, it, vi } from 'vitest'
import { createSingleFlightRefresh } from './auth-refresh'

describe('createSingleFlightRefresh', () => {
  it('shares one refresh request between concurrent callers and resets afterwards', async () => {
    const refresh = vi.fn(async () => 'new-access-token')
    const singleFlight = createSingleFlightRefresh(refresh)

    const [first, second, third] = await Promise.all([
      singleFlight(), singleFlight(), singleFlight()
    ])

    expect([first, second, third]).toEqual([
      'new-access-token', 'new-access-token', 'new-access-token'
    ])
    expect(refresh).toHaveBeenCalledTimes(1)

    await singleFlight()
    expect(refresh).toHaveBeenCalledTimes(2)
  })

  it('rejects every concurrent caller on failure and permits a later retry', async () => {
    const refresh = vi.fn()
      .mockRejectedValueOnce(new Error('refresh rejected'))
      .mockResolvedValueOnce('recovered-token')
    const singleFlight = createSingleFlightRefresh(refresh)

    const results = await Promise.allSettled([
      singleFlight(), singleFlight(), singleFlight()
    ])

    expect(results.map((result) => result.status)).toEqual(['rejected', 'rejected', 'rejected'])
    expect(refresh).toHaveBeenCalledTimes(1)
    await expect(singleFlight()).resolves.toBe('recovered-token')
    expect(refresh).toHaveBeenCalledTimes(2)
  })
})
