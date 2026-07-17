export function isTerminalStatus(status?: string): boolean {
  return status === 'SUCCESS' || status === 'FAILED'
}

export function shouldLoadContext(
  contextVersion: string | undefined,
  loadedContextVersion: string | undefined,
  manual: boolean
): boolean {
  return Boolean(contextVersion && (manual || contextVersion !== loadedContextVersion))
}

export function nextPollDelay(retryAttempt: number, random = Math.random): number {
  const base = retryAttempt === 0
    ? 2_000
    : Math.min(30_000, 2_000 * (2 ** Math.min(4, retryAttempt)))
  return retryAttempt === 0 ? base : Math.max(500, Math.floor(random() * base))
}
