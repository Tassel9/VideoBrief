import { useCallback, useEffect, useState } from 'react'
import {
  ApiError,
  cancelEvidenceBoardRun,
  getEvidenceBoard,
  type EvidenceBoardSnapshot,
} from '../api/docflow'

const TERMINAL_RUN_STATES = new Set(['succeeded', 'failed', 'cancelled'])

function shortId(value: string): string {
  return value.length > 18 ? `${value.slice(0, 10)}…${value.slice(-5)}` : value
}

export function EvidenceBoardPanel({ runId }: { runId?: string | null }) {
  const [board, setBoard] = useState<EvidenceBoardSnapshot | null>(null)
  const [error, setError] = useState('')
  const [cancelling, setCancelling] = useState(false)

  const refresh = useCallback(async () => {
    if (!runId) return
    try {
      setBoard(await getEvidenceBoard(runId))
      setError('')
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 404) {
        setBoard(null)
        setError('')
        return
      }
      setError(cause instanceof Error ? cause.message : '无法读取多 Agent 任务板')
    }
  }, [runId])

  useEffect(() => {
    if (!runId) return
    let active = true
    const poll = async () => {
      if (active) await refresh()
    }
    void poll()
    const timer = window.setInterval(() => void poll(), 2500)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [runId, refresh])

  if (!runId || (!board && !error)) return null

  const cancel = async () => {
    if (!board || TERMINAL_RUN_STATES.has(board.run.status)) return
    setCancelling(true)
    try {
      await cancelEvidenceBoardRun(board)
      await refresh()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '取消运行失败')
    } finally {
      setCancelling(false)
    }
  }

  return (
    <section className="mx-auto mb-4 max-w-4xl rounded-lg border border-zinc-200 bg-white p-4" aria-label="多 Agent 任务板">
      {error ? <p role="alert" className="mb-3 rounded border border-red-200 bg-red-50 p-2 text-sm text-red-700">{error}</p> : null}
      {board ? (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold">EvidenceBoard</h2>
              <p className="mt-1 text-xs text-zinc-500">运行 {shortId(board.run.run_id)} · 事件游标 {board.event_cursor}</p>
            </div>
            <div className="flex items-center gap-2">
              <span className="rounded-full bg-zinc-100 px-2 py-1 text-xs font-medium text-zinc-700">{board.run.status}</span>
              {!TERMINAL_RUN_STATES.has(board.run.status) ? (
                <button type="button" onClick={() => void cancel()} disabled={cancelling} className="rounded border border-zinc-300 px-2 py-1 text-xs text-zinc-700 disabled:opacity-50">
                  {cancelling ? '取消中…' : '取消运行'}
                </button>
              ) : null}
            </div>
          </div>

          {board.progress?.progress?.reason_summary ? (
            <p className="mt-3 rounded bg-zinc-50 px-3 py-2 text-xs text-zinc-600">
              {board.progress.progress.reason_summary}
            </p>
          ) : null}

          <div className="mt-4 grid gap-3 md:grid-cols-2">
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wide text-zinc-500">WorkItems</h3>
              <div className="mt-2 space-y-2">
                {board.work_items.map((item) => (
                  <div key={item.work_item_id} className="rounded border border-zinc-200 p-2 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium">{item.required_capabilities?.join(', ') || shortId(item.work_item_id)}</span>
                      <span>{item.status}</span>
                    </div>
                    <p className="mt-1 text-zinc-500">
                      {item.owner_agent_id ? `${item.owner_agent_id}@${item.owner_agent_version ?? '?'}` : '未认领'} · 尝试 {item.attempt}/{item.max_attempts}
                    </p>
                    {item.wait_reason ? <p className="mt-1 text-amber-700">{item.wait_reason}</p> : null}
                  </div>
                ))}
              </div>
            </div>

            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wide text-zinc-500">Artifacts</h3>
              <div className="mt-2 space-y-2">
                {board.artifacts.length ? board.artifacts.map((artifact) => (
                  <div key={artifact.artifact_id} className="rounded border border-zinc-200 p-2 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium">{artifact.artifact_type} v{artifact.artifact_version}</span>
                      <span>{artifact.review_state}</span>
                    </div>
                    <p className="mt-1 text-zinc-500">
                      {artifact.owner_agent_id} · {artifact.adoption_state} · 证据 {artifact.evidence_refs?.length ?? 0}
                    </p>
                  </div>
                )) : <p className="rounded border border-dashed border-zinc-200 p-3 text-xs text-zinc-400">尚无产物</p>}
              </div>
            </div>
          </div>
        </>
      ) : null}
    </section>
  )
}
