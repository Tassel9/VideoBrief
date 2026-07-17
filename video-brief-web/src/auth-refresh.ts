export function createSingleFlightRefresh<T, A extends unknown[]>(
  refresh: (...args: A) => Promise<T>
): (...args: A) => Promise<T> {
  let pending: Promise<T> | null = null
  return (...args: A) => {
    if (!pending) {
      pending = refresh(...args).finally(() => {
        pending = null
      })
    }
    return pending
  }
}
