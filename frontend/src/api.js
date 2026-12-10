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
export function upload(path, form, { onProgress, signal, timeout = 20 * 60 * 1000 } = {}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', path)
    xhr.setRequestHeader('X-Requested-With', 'XMLHttpRequest')
    xhr.timeout = timeout
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress?.(e.loaded / e.total) }
    xhr.onload = () => {
      let data = null
      try { data = JSON.parse(xhr.responseText) } catch { /* not JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(data)
      if (xhr.status === 401) window.dispatchEvent(new Event('session-expired'))
      reject(new ApiError(xhr.status, data))
    }
    xhr.onerror = () => reject(new ApiError(0, { code: 'network', message: 'Cannot reach the server. Check the connection and try again.', retryable: true }))
    xhr.ontimeout = () => reject(new ApiError(0, { code: 'timeout', message: 'The upload took too long. Try again, or use a smaller file.', retryable: true }))
    xhr.onabort = () => reject(new ApiError(0, { code: 'cancelled', message: 'Upload cancelled.' }))
    signal?.addEventListener('abort', () => xhr.abort())
    xhr.send(form)
  })
}

export const fmtSize = (bytes) => (bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`)
