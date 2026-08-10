import { useState } from 'react'
import {
  ApiError,
  type HumanDecision,
  type HumanGate,
  decideHumanGate,
  getHumanGate,
} from '../api/docflow'

const DECISION_LABELS: Record<HumanDecision, string> = {
  approve: '批准并继续',
  reject: '拒绝',
  modify: '修改后继续',
  replan: '要求重规划',
  cancel: '取消运行',
}

function text(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

export function HumanGateCard({
  gate: initialGate,
  onResolved,
}: {
  gate: HumanGate
  onResolved?: (gate: HumanGate) => void
}) {
  const [gate, setGate] = useState(initialGate)
  const [reason, setReason] = useState('')
  const [resolutionCode, setResolutionCode] = useState(gate.allowed_resolution_codes[0] ?? '')
  const [editedPayload, setEditedPayload] = useState('{}')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const expired = gate.status === 'expired'
  const pending = gate.status === 'pending' && !expired
  const summary = text(gate.public_payload.summary, '该操作需要人工确认。')
  const riskReason = text(gate.public_payload.risk_reason, text(gate.risk_snapshot.reason))
  const riskLevel = text(gate.public_payload.risk_level, text(gate.risk_snapshot.risk_level, 'unknown'))

  async function decide(decision: HumanDecision) {
    if (!pending || busy) return
    setBusy(true)
    setError('')
    try {
      let parsed: Record<string, unknown> | undefined
      if (decision === 'modify') {
        const value: unknown = JSON.parse(editedPayload)
        if (!value || Array.isArray(value) || typeof value !== 'object') {
          throw new Error('修改后的参数必须是 JSON 对象')
        }
        parsed = value as Record<string, unknown>
      }
      if (['reject', 'modify', 'replan'].includes(decision) && !reason.trim()) {
        throw new Error('拒绝、修改或重规划时必须填写决策说明')
      }
      const response = await decideHumanGate({
        gate,
        decision,
        reasonText: reason,
        reasonCode: reason ? 'reviewer_reason' : '',
        resolutionCode,
        editedPayload: parsed,
      })
      setGate(response.gate)
      onResolved?.(response.gate)
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        try {
          const latest = await getHumanGate(gate.gate_id)
          setGate(latest)
          setError('该审批已被更新，已加载最新状态。')
        } catch {
          setError('审批状态已变化，请刷新后重试。')
        }
      } else {
        setError(cause instanceof Error ? cause.message : '提交决策失败')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-950" aria-label="人工审批">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="font-semibold">需要人工决策：{gate.tool_name || gate.gate_type}</p>
          <p className="mt-1 text-amber-800">{summary}</p>
        </div>
        <span className="rounded bg-white px-2 py-1 text-xs font-medium">
          {gate.status === 'pending' && expired ? 'expired' : gate.status}
        </span>
      </div>
      <dl className="mt-3 grid gap-1 text-xs sm:grid-cols-2">
        <div><dt className="inline font-medium">风险：</dt><dd className="inline">{riskLevel}</dd></div>
        <div><dt className="inline font-medium">审核阶段：</dt><dd className="inline">{gate.review_stage}/{gate.review_stage_count}</dd></div>
        {gate.reviewer_policy?.roles?.length ? <div><dt className="inline font-medium">审核角色：</dt><dd className="inline">{gate.reviewer_policy.roles.join(', ')}</dd></div> : null}
        {gate.reviewer_policy?.separation_of_duty ? <div><dt className="inline font-medium">职责分离：</dt><dd className="inline">本阶段须由不同审核人处理</dd></div> : null}
        {riskReason ? <div className="sm:col-span-2"><dt className="inline font-medium">原因：</dt><dd className="inline">{riskReason}</dd></div> : null}
        <div className="sm:col-span-2"><dt className="inline font-medium">Gate：</dt><dd className="inline break-all">{gate.gate_id}</dd></div>
      </dl>

      {pending ? (
        <div className="mt-3 space-y-2">
          <label className="block text-xs font-medium">
            决策说明（可选）
            <textarea
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              className="mt-1 min-h-16 w-full rounded border border-amber-200 bg-white p-2 font-normal"
              maxLength={4000}
            />
          </label>
          {gate.allowed_resolution_codes.length > 0 ? (
            <label className="block text-xs font-medium">
              处理方式
              <select
                value={resolutionCode}
                onChange={(event) => setResolutionCode(event.target.value)}
                className="mt-1 w-full rounded border border-amber-200 bg-white p-2 font-normal"
              >
                {gate.allowed_resolution_codes.map((code) => <option key={code} value={code}>{code}</option>)}
              </select>
            </label>
          ) : null}
          {gate.allowed_decisions.includes('modify') ? (
            <label className="block text-xs font-medium">
              修改后的工具参数（JSON，仅在“修改后继续”时提交）
              <textarea
                aria-label="修改后的工具参数"
                value={editedPayload}
                onChange={(event) => setEditedPayload(event.target.value)}
                className="mt-1 min-h-20 w-full rounded border border-amber-200 bg-white p-2 font-mono font-normal"
              />
            </label>
          ) : null}
          <div className="flex flex-wrap gap-2">
            {gate.allowed_decisions.map((decision) => (
              <button
                key={decision}
                type="button"
                disabled={busy}
                onClick={() => decide(decision)}
                className="rounded border border-amber-300 bg-white px-3 py-1.5 text-xs font-medium hover:bg-amber-100 disabled:opacity-50"
              >
                {DECISION_LABELS[decision]}
              </button>
            ))}
          </div>
        </div>
      ) : null}
      {error ? <p role="alert" className="mt-2 text-xs text-red-700">{error}</p> : null}
    </section>
  )
}
