import assert from 'node:assert/strict'
import test from 'node:test'
import { useAnalysisWorkspace } from './useAnalysisWorkspace.js'

async function openReport(t) {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true, value: { getItem: () => null, setItem() {} }
  })
  t.after(() => {
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage)
    else delete globalThis.localStorage
  })

  let running = false
  t.mock.method(globalThis, 'fetch', async url => {
    switch (url.split('?')[0]) {
      case '/media/playback': return new Response('video.mp4')
      case '/analysis/analysis-status': return Response.json({ state: 'COMPLETED', result: '已有报告' })
      case '/analysis/agent-plan': return Response.json(running ? null : { tasks: ['原计划'] })
      case '/analysis/agent-trace': return Response.json(null)
      case '/analysis/agent-evaluation': return Response.json({ criticPassed: true })
      case '/analysis/agent-feedback': return new Response()
      case '/analysis/ai':
        running = true
        return new Response(null, { status: 202 })
      default: throw new Error('Unexpected request ' + url)
    }
  })

  let notify
  const started = new Promise(resolve => { notify = resolve })
  const workspace = useAnalysisWorkspace({
    taskStreams: {
      has: () => false,
      start(id, type, scope, path, onEvent, onError) { notify(onError) }
    },
    showMessage() {}
  })
  await workspace.openAgent({ id: 7, filename: 'video.mp4' })
  const state = workspace.sidebar.value
  const submitNext = async () => {
    workspace.startNewAnalysis()
    state.goal = '新的分析目标'
    await workspace.submitAgent()
    return started
  }
  return { workspace, state, submitNext }
}

test('a new analysis clears the previous report feedback, evaluation and plan', async t => {
  const { workspace, state, submitNext } = await openReport(t)
  await workspace.sendFeedback(1)
  assert.equal(state.feedback, 1)
  assert.equal(state.evaluation.criticPassed, true)
  assert.deepEqual(state.plan.tasks, ['原计划'])

  await submitNext()
  assert.equal(state.loading, true)
  assert.equal(state.feedback, null)
  assert.equal(state.evaluation, null)
  assert.equal(state.plan, null)
})

test('a terminal event stream error returns the analysis to the composer with an error', async t => {
  const { state, submitNext } = await openReport(t)
  const onError = await submitNext()
  assert.equal(state.mode, 'result')
  t.mock.method(console, 'warn', () => {})
  onError(new Error('任务事件流已断开'), 1, true)
  assert.equal(state.loading, false)
  assert.equal(state.mode, 'compose')
  assert.ok(state.error.trim())
})