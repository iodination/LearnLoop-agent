import { ApiError, clientFetch, get, request } from '../../api/request'

const root = '/plugins/ingest'
export const listMaterials = (limit, offset) => get(root + '/materials', { query: { limit, offset } })
export const getMaterial = id => get(root + '/materials/' + encodeURIComponent(id))
export const deleteMaterial = id => request(root + '/materials/' + encodeURIComponent(id), { method: 'DELETE' })

// 平台 request 会将 body 编码为 JSON。上传时由浏览器填写 multipart boundary。
export async function uploadMaterial(file) {
  const body = new FormData()
  body.append('file', file)
  const response = await clientFetch('/api' + root + '/upload', { method: 'POST', body })
  const payload = await response.json().catch(() => null)
  if (!response.ok || !payload?.success) {
    throw new ApiError(payload?.error || `上传失败（HTTP ${response.status}），请刷新列表后重试`, {
      code: payload?.code, status: response.status,
    })
  }
  return payload.data
}

export function fileSize(bytes) {
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB'
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB'
}
