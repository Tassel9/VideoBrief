import { useCallback, useEffect, useState } from 'react'
import { ApiError, type AgentRun, type HumanGate, getAgentRun, listHumanGates } from '../api/docflow'
import { HumanGateCard } from './HumanGateCard'

const WATCHED_RUNS_KEY = 'docflow_hitl_watched_runs'

function loadWatchedRuns(): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(WATCHED_RUNS_KEY) ?? '[]')
    return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
  } catch {
    return []
  }
}

export function HumanGatePanel({
  enabled,
  onRunCompleted,
}: {
  enabled: boolean
  onRunCompleted?: (run: AgentRun) => void
}) {
  const [gates, setGates] = useState<HumanGate[]>([])
  const [error, setError] = useState('')
  const [watchedRuns, setWatchedRuns] = useState<string[]>(loadWatchedRuns)

  const refresh = useCallback(async () => {
    if (!enabled) return
    try {
      setGates(await listHumanGates())
      setError('')
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 503) {
        setGates([])
        return
      }
      setError(cause instanceof Error ? cause.message : '无法读取待审批操作')
    }
  }, [enabled])

  useEffect(() => {
    if (!enabled) return
    const initial = window.setTimeout(() => void refresh(), 0)
    const timer = window.setInterval(() => void refresh(), 5000)
    return () => {
      window.clearTimeout(initial)
      window.clearInterval(timer)
    }
  }, [enabled, refresh])

  useEffect(() => {
    try {
      localStorage.setItem(WATCHED_RUNS_KEY, JSON.stringify(watchedRuns))
    } catch {
      // Browser storage is only a reconnect aid; server state remains authoritative.
    }
    if (!enabled || watchedRuns.length === 0) return
    let active = true
    const poll = async () => {
      for (const runId of watchedRuns) {
        try {
          const run = await getAgentRun(runId)
          if (active && ['succeeded', 'failed', 'cancelled'].includes(run.status)) {
            onRunCompleted?.(run)
            setWatchedRuns((items) => items.filter((item) => item !== runId))
          }
        } catch (cause) {
          if (cause instanceof ApiError && cause.status === 404) {
            setWatchedRuns((items) => items.filter((item) => item !== runId))
          }
        }
      }
    }
    void poll()
    const timer = window.setInterval(() => void poll(), 2000)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [enabled, watchedRuns, onRunCompleted])

  if (!enabled || (!gates.length && !error)) return null

  return (
    <div className="mx-auto mb-4 flex max-w-4xl flex-col gap-3" aria-label="待人工处理">
      {error ? <p role="alert" className="rounded border border-red-200 bg-red-50 p-2 text-sm text-red-700">{error}</p> : null}
      {gates.map((gate) => (
        <HumanGateCard
          key={gate.gate_id}
          gate={gate}
          onResolved={() => {
            setGates((items) => items.filter((item) => item.gate_id !== gate.gate_id))
            setWatchedRuns((items) => items.includes(gate.run_id) ? items : [...items, gate.run_id])
          }}
        />
      ))}
    </div>
  )
}
