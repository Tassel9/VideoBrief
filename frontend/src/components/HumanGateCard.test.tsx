import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { HumanGate } from '../api/docflow'

const gate: HumanGate = {
  gate_id: 'gate_123456789012',
  run_id: 'run_123456789012',
  execution_id: 'execution_123456789012',
  gate_type: 'tool_approval',
  status: 'pending',
  checkpoint_version: 3,
  tool_name: 'write_file',
  public_payload: { summary: '写入报告', risk_level: 'high', risk_reason: '外部副作用' },
  risk_snapshot: {},
  allowed_decisions: ['approve', 'reject', 'modify'],
  allowed_resolution_codes: [],
  review_stage: 1,
  review_stage_count: 1,
  expires_at: '2099-01-01T00:00:00Z',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

describe('HumanGateCard', () => {
  afterEach(() => {
    vi.resetModules()
    vi.restoreAllMocks()
  })

  it('renders only the server-authorized decision buttons and submits asynchronously', async () => {
    const decideHumanGate = vi.fn().mockResolvedValue({
      gate: { ...gate, status: 'approved', decision_type: 'approve' },
      resume_status: 'scheduled',
    })
    vi.doMock('../api/docflow', async (loadOriginal) => ({
      ...await loadOriginal<typeof import('../api/docflow')>(),
      decideHumanGate,
    }))
    const { HumanGateCard } = await import('./HumanGateCard')
    render(<HumanGateCard gate={gate} />)

    expect(screen.getByText('写入报告')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '批准并继续' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '要求重规划' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '批准并继续' }))
    expect(decideHumanGate).toHaveBeenCalledWith(expect.objectContaining({
      gate,
      decision: 'approve',
    }))
    expect(await screen.findByText('approved')).toBeInTheDocument()
  })

  it('validates modified parameters before calling the API', async () => {
    const decideHumanGate = vi.fn()
    vi.doMock('../api/docflow', async (loadOriginal) => ({
      ...await loadOriginal<typeof import('../api/docflow')>(),
      decideHumanGate,
    }))
    const { HumanGateCard } = await import('./HumanGateCard')
    render(<HumanGateCard gate={gate} />)

    const editor = screen.getByLabelText('修改后的工具参数')
    fireEvent.change(editor, { target: { value: '[]' } })
    await userEvent.click(screen.getByRole('button', { name: '修改后继续' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('JSON 对象')
    expect(decideHumanGate).not.toHaveBeenCalled()
  })
})
