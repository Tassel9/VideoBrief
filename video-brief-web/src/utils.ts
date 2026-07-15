import SparkMD5 from 'spark-md5'

export const DEFAULT_CHUNK_SIZE = 5 * 1024 * 1024

function readBuffer(blob: Blob): Promise<ArrayBuffer> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result as ArrayBuffer)
    reader.onerror = () => reject(reader.error)
    reader.readAsArrayBuffer(blob)
  })
}

export async function md5Blob(blob: Blob): Promise<string> {
  return SparkMD5.ArrayBuffer.hash(await readBuffer(blob))
}

export async function md5File(
  file: File,
  chunkSize = DEFAULT_CHUNK_SIZE,
  onProgress?: (value: number) => void
): Promise<string> {
  const spark = new SparkMD5.ArrayBuffer()
  const chunks = Math.ceil(file.size / chunkSize)
  for (let index = 0; index < chunks; index += 1) {
    spark.append(await readBuffer(file.slice(index * chunkSize, Math.min(file.size, (index + 1) * chunkSize))))
    onProgress?.(Math.round(((index + 1) / chunks) * 100))
  }
  return spark.end()
}

export function formatBytes(value: number): string {
  if (value < 1024) return `${value} B`
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KB`
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MB`
  return `${(value / 1024 ** 3).toFixed(2)} GB`
}

export function formatTime(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  return [hours, minutes, seconds].map((part) => String(part).padStart(2, '0')).join(':')
}
