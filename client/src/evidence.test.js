import test from 'node:test'
import assert from 'node:assert/strict'
import { formatEvidenceTime, reportEvidence, activeTimestamp } from './evidence.js'
import { demos, matchExamples } from './demoData.js'

test('indexes server citations in time order and ignores timestamps in follow-ups', () => {
  const report = '## 视频证据\n- [65:40] ASR+OCR：后段\n- [03:45] OCR：标题\n- [03:45] ASR: 讲解\n\n## 追问\n- [01:00] ASR：另一处'
  const hits = reportEvidence(report)
  assert.deepEqual(hits.map(hit => hit.snippet), ['标题', '讲解', '后段'])
  assert.equal(formatEvidenceTime(hits[0].startMs), '03:45')
  assert.equal(formatEvidenceTime(hits[2].startMs), '01:05:40')
  assert.deepEqual(reportEvidence('## 练习建议'), [])
})

test('each sample question and its timestamps stay within the selected example', () => {
  for (const course of demos) {
    const first = matchExamples(course, course.prompt)[0]
    assert.ok(first)
    assert.ok(course.hits.some(hit => hit.snippet === first.snippet))
    for (const hit of course.hits) assert.ok(course.content.includes('[' + formatEvidenceTime(hit.startMs) + ']'))
    assert.equal(matchExamples(course, '火星探险').length, 0)
  }
})

test('playback follows the latest elapsed timestamp in relevance-ranked results', () => {
  const hits = [{ startMs: 20000 }, { startMs: 10000 }, { startMs: 35000 }]
  assert.equal(activeTimestamp(hits, 0), null)
  assert.equal(activeTimestamp(hits, 20000), hits[0])
  assert.equal(activeTimestamp(hits, 29000), hits[0])
  assert.equal(activeTimestamp(hits, 12900), hits[1])
})
