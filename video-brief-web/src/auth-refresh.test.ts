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
})
