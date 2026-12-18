export function formatEvidenceTime(timestampMs) {
  const seconds = Math.max(0, Math.floor(Number(timestampMs) / 1000))
  const hours = Math.floor(seconds / 3600)
  const pad = value => String(value).padStart(2, '0')
  return (hours ? pad(hours) + ':' : '') + pad(Math.floor(seconds / 60) % 60) + ':' + pad(seconds % 60)
}

// Keep the server's original citation text in the report. Build a chronological
// index from the evidence section only, without including times from follow-ups.
export function reportEvidence(markdown) {
  const section = markdown.split(/^##\s+视频证据\s*$/m)[1]?.split(/^##\s+/m)[0] || ''
  const hits = []
  for (const line of section.split('\n')) {
    const match = line.match(/^\s*[-*]\s+\[(?:(\d+):)?(\d+):(\d{2})\]\s*([^：:]+)[：:]\s*(.+)$/)
    if (!match) continue
    const [, hour = 0, minute, second, source, snippet] = match
    const startMs = (Number(hour) * 3600 + Number(minute) * 60 + Number(second)) * 1000
    hits.push({ startMs, source: source.trim(), snippet: snippet.trim() })
  }
  return hits.sort((a, b) => a.startMs - b.startMs)
}

// 检索结果按相关度排序，播放高亮要按时间查找。
export function activeTimestamp(hits, position) {
  return hits.reduce((best, hit) =>
    hit.startMs <= position && (!best || hit.startMs > best.startMs) ? hit : best, null)
}
