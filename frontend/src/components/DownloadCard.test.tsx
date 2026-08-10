import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

const generatedFile = {
  filename: 'report.docx',
  format: 'docx',
  size: 2048,
  download_url: '/documents/download/report.docx',
  mime_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
}

describe('buildDownloadUrl', () => {
  afterEach(() => {
    vi.resetModules()
    vi.doUnmock('../api/docflow')
  })

  it('prefixes relative download paths with the API origin', async () => {
    const { buildDownloadUrl } = await import('./downloadUrl')

    expect(buildDownloadUrl('/documents/download/report.docx', 'http://127.0.0.1:8010')).toBe(
      'http://127.0.0.1:8010/documents/download/report.docx'
    )
  })

  it('keeps absolute download URLs unchanged', async () => {
    const { buildDownloadUrl } = await import('./downloadUrl')

    expect(buildDownloadUrl('https://example.com/report.docx', 'http://127.0.0.1:8010')).toBe(
      'https://example.com/report.docx'
    )
  })
})

describe('DownloadCard', () => {
  afterEach(() => {
    vi.resetModules()
    vi.doUnmock('../api/docflow')
    vi.restoreAllMocks()
  })

  it('renders the download link against the API origin', async () => {
    vi.doMock('../api/docflow', () => ({ getApiBaseUrl: () => 'http://127.0.0.1:8010' }))
    const { DownloadCard } = await import('./DownloadCard')

    render(<DownloadCard file={generatedFile} />)

    expect(screen.getByRole('link')).toHaveAttribute(
      'href',
      'http://127.0.0.1:8010/documents/download/report.docx'
    )
  })

  it('copies the resolved API-origin download link', async () => {
    vi.doMock('../api/docflow', () => ({ getApiBaseUrl: () => 'http://127.0.0.1:8010' }))
    const writeText = vi.fn()
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const { DownloadCard } = await import('./DownloadCard')

    render(<DownloadCard file={generatedFile} />)
    await userEvent.click(screen.getByRole('button'))

    expect(writeText).toHaveBeenCalledWith('http://127.0.0.1:8010/documents/download/report.docx')
  })
})
