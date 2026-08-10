import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const getEvidenceBoard = vi.fn()
const cancelEvidenceBoardRun = vi.fn()

vi.mock('../api/docflow', async (loadOriginal) => ({
  ...await loadOriginal<typeof import('../api/docflow')>(),
  getEvidenceBoard,
  cancelEvidenceBoardRun,
}))

const board = {
  run: { run_id: 'run_12345678901234567890', request_id: 'request-1', status: 'running', run_version: 3, lease_epoch: 1, pending_gates: [], created_at: '', updated_at: '' },
  work_items: [{ work_item_id: 'work-1', status: 'running', required_capabilities: ['technical_analysis'], owner_agent_id: 'technical', owner_agent_version: 'v1', attempt: 1, max_attempts: 3, version: 2 }],
  artifacts: [{ artifact_id: 'artifact-1', artifact_type: 'technical_analysis', artifact_version: 1, owner_agent_id: 'technical', review_state: 'accepted', adoption_state: 'pending', content_hash: 'hash', evidence_refs: [{ evidence_id: 'evidence-1' }] }],
  reviews: [],
  progress: { ledger_version: 2, progress: { reason_summary: '等待剩余 Agent 完成', next_action: 'wait' } },
  event_cursor: 8,
  snapshot_hash: 'snapshot',
}

describe('EvidenceBoardPanel', () => {
  beforeEach(() => {
    getEvidenceBoard.mockReset().mockResolvedValue(board)
    cancelEvidenceBoardRun.mockReset().mockResolvedValue({ ...board.run, status: 'cancelled' })
  })

  it('renders only public coordination state and artifact evidence counts', async () => {
    const { EvidenceBoardPanel } = await import('./EvidenceBoardPanel')
    render(<EvidenceBoardPanel runId={board.run.run_id} />)

    expect(await screen.findByRole('heading', { name: 'EvidenceBoard' })).toBeInTheDocument()
    expect(screen.getAllByText(/technical_analysis/)).toHaveLength(2)
    expect(screen.getByText(/证据 1/)).toBeInTheDocument()
    expect(screen.getByText('等待剩余 Agent 完成')).toBeInTheDocument()
  })

  it('cancels with the displayed run version and refreshes the board', async () => {
    const { EvidenceBoardPanel } = await import('./EvidenceBoardPanel')
    render(<EvidenceBoardPanel runId={board.run.run_id} />)
    await screen.findByRole('heading', { name: 'EvidenceBoard' })

    await userEvent.click(screen.getByRole('button', { name: '取消运行' }))
    expect(cancelEvidenceBoardRun).toHaveBeenCalledWith(board)
    await waitFor(() => expect(getEvidenceBoard).toHaveBeenCalledTimes(2))
  })
})
