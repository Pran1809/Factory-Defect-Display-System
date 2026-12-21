// Small fetch wrapper: sends the session cookie and the security header, normalises errors.

export class ApiError extends Error {
  constructor(status, body) {
    super(body?.message || body?.detail || `Request failed (${status})`)
    this.status = status
    this.code = body?.code || 'error'
    this.body = body || {}
  }
}

export async function api(path, { method = 'GET', json, form, timeout = 30000, signal } = {}) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort('timeout'), timeout)
  if (signal) signal.addEventListener('abort', () => controller.abort('cancelled'))
  const headers = { 'X-Requested-With': 'XMLHttpRequest' }
  let body
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(json)
  } else if (form) {
    body = form
  }
  let res
  try {
    res = await fetch(path, { method, headers, body, credentials: 'same-origin', signal: controller.signal })
  } catch (e) {
    if (controller.signal.reason === 'timeout') {
      throw new ApiError(0, { code: 'timeout', message: 'The server took too long to respond. Please try again.', retryable: true })
    }
    throw new ApiError(0, { code: 'network', message: 'Cannot reach the server. Check the connection and try again.', retryable: true })
  } finally {
    clearTimeout(timer)
  }
  const data = res.status === 204 ? null : await res.json().catch(() => null)
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith('/api/auth/')) {
      window.dispatchEvent(new Event('session-expired'))
    }
    throw new ApiError(res.status, data)
  }
  return data
}

export const fmtDate = (iso) =>
  iso ? new Date(iso.length === 10 ? iso + 'T00:00:00' : iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) : ''

export const fmtDateTime = (iso) =>
  iso ? new Date(iso).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : ''

/** Upload a FormData with a progress callback (fetch cannot report upload progress). Errors are ApiError, like api(). */
export function upload(path, form, opts = {}) {
  return send('POST', path, form, opts)
}

/**
 * Send a body with upload progress. `external`: a signed storage link on another site (Supabase): no app headers,
 * no cookies, and the storage service's own error message is shown.
 */
function send(method, url, body, { onProgress, signal, timeout = 20 * 60 * 1000, headers = {}, external = false } = {}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open(method, url)
    if (!external) xhr.setRequestHeader('X-Requested-With', 'XMLHttpRequest')
    Object.entries(headers).forEach(([k, v]) => xhr.setRequestHeader(k, v))
    xhr.timeout = timeout
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress?.(e.loaded / e.total) }
    xhr.onload = () => {
      let data = null
      try { data = JSON.parse(xhr.responseText) } catch { /* not JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(data)
      if (!external && xhr.status === 401) window.dispatchEvent(new Event('session-expired'))
      if (external) {
        const why = data?.message || data?.error || `status ${xhr.status}`
        const big = xhr.status === 413 || /too large|exceeded the maximum/i.test(why)
        return reject(new ApiError(xhr.status, {
          code: big ? 'too_large' : 'storage_rejected',
          message: big ? 'The file is larger than the storage bucket allows.' : `File storage refused the upload (${why}).`,
        }))
      }
      reject(new ApiError(xhr.status, data))
    }
    xhr.onerror = () => reject(new ApiError(0, { code: 'network', message: 'Cannot reach the server. Check the connection and try again.', retryable: true }))
    xhr.ontimeout = () => reject(new ApiError(0, { code: 'timeout', message: 'The upload took too long. Try again, or use a smaller file.', retryable: true }))
    xhr.onabort = () => reject(new ApiError(0, { code: 'cancelled', message: 'Upload cancelled.' }))
    signal?.addEventListener('abort', () => xhr.abort())
    xhr.send(body)
  })
}

const TYPES = { jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', webp: 'image/webp', mp4: 'video/mp4', webm: 'video/webm' }
const typeOf = (file) => file.type || TYPES[(file.name.split('.').pop() || '').toLowerCase()] || 'application/octet-stream'

/**
 * Upload ONE photo or video of a part straight to the private storage bucket:
 *   1. the server checks part, category, type, size and limits and gives a one-time link for one exact path
 *   2. the browser uploads the file with that link (no storage key is ever in the browser)
 *   3. the server checks the file that arrived and records it; it returns the complaint detail like upload()
 */
export async function uploadDirect(complaintId, { partId, label, file }, { onProgress, signal } = {}) {
  const base = `/api/admin/complaints/${complaintId}/media`
  const link = await api(`${base}/upload-url`, {
    method: 'POST', signal,
    json: { part_id: partId, label, filename: file.name, size: file.size, content_type: typeOf(file) },
  })
  const form = new FormData()
  form.append('cacheControl', '31536000')
  form.append('', file)
  await send(link.method || 'PUT', link.upload_url, form, { onProgress, signal, external: true, headers: { 'x-upsert': 'false' } })
  return api(`${base}/complete`, { method: 'POST', json: { ticket: link.ticket }, signal, timeout: 5 * 60 * 1000 })
}

export const fmtSize = (bytes) => (bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`)

// Lists that rarely change (plants, defect categories, upload limits) were asked for again on every screen.
// They are kept for a minute; a screen that opens within that time uses the copy instead of another request.
const memo = new Map()
export function apiCached(path, ttlMs = 60000) {
  const hit = memo.get(path)
  if (hit && Date.now() - hit.at < ttlMs) return hit.promise
  const promise = api(path).catch((e) => { memo.delete(path); throw e })
  memo.set(path, { at: Date.now(), promise })
  return promise
}
