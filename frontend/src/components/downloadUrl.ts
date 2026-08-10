import { getApiBaseUrl } from '../api/docflow'

export function buildDownloadUrl(downloadUrl: string, apiBaseUrl = getApiBaseUrl()): string {
  if (/^https?:\/\//i.test(downloadUrl)) return downloadUrl
  if (!apiBaseUrl) return downloadUrl
  return `${apiBaseUrl.replace(/\/+$/, '')}/${downloadUrl.replace(/^\/+/, '')}`
}
