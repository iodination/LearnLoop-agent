/**
 * 统一的请求封装。
 *
 * 后端所有接口都返回同一外层结构（需求 7.1 节统一约束 1）：
 *   成功 { success: true, data }
 *   失败 { success: false, error, code }
 * 所以前端只需要这一个入口处理"成功取 data、失败抛 ApiError"，
 * 每个页面不必再自带一层 if (!res.ok) 判断。
 *
 * SEC-01：除 /api/health 外，所有 /api 请求都需要本机会话 Cookie；非安全方法还要带
 * `X-MKAP-Client: web` 自定义头。会话由 POST /api/auth/session 建立（HttpOnly +
 * SameSite=Strict）。服务重启导致 401 时这里会自动重建会话并重试一次。
 */

const BASE = '/api'
const DEFAULT_TIMEOUT = 30_000
const CLIENT_HEADER = 'X-MKAP-Client'
const CLIENT_VALUE = 'web'
const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS'])

export class ApiError extends Error {
  constructor(message, { code = 'UNKNOWN', status = 0, payload = null } = {}) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = status
    this.payload = payload
  }
}

/** 把错误码翻译成用户能照着做的动作（NFR-U2：错误提示必须可执行）。 */
export function describeError(error) {
  if (error instanceof ApiError) {
    if (error.code === 'NETWORK' || error.status === 0) {
      return '无法连接后端：请确认 Flask 已在 127.0.0.1:5000 启动'
    }
    return error.message || `${error.code}`
  }
  return error?.message || String(error)
}

let sessionPromise = null

/** 建立本机会话（幂等）。force=true 用于 401 后重建。 */
export function ensureSession(force = false) {
  if (!sessionPromise || force) {
    sessionPromise = fetch('/api/auth/session', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { [CLIENT_HEADER]: CLIENT_VALUE },
    })
      .then((res) => {
        if (!res.ok) {
          throw new ApiError('无法建立本机会话，请确认后端已启动', {
            code: 'NO_SESSION',
            status: res.status,
          })
        }
      })
      .catch((err) => {
        sessionPromise = null
        throw err
      })
  }
  return sessionPromise
}

async function openSession(force = false) {
  try {
    await ensureSession(force)
  } catch (err) {
    if (err instanceof ApiError) throw err
    throw new ApiError('网络连接失败：无法建立本机会话', { code: 'NETWORK' })
  }
}

/**
 * 供上传（FormData）等无法走 request() 的原始 fetch 使用：
 * 自动建立会话、附加客户端标识头，并在会话失效时重试一次。
 */
export async function clientFetch(url, options = {}) {
  const method = String(options.method || 'GET').toUpperCase()
  const mutating = !SAFE_METHODS.has(method)
  const send = () => {
    const headers = { ...(options.headers || {}) }
    if (mutating) headers[CLIENT_HEADER] = CLIENT_VALUE
    return fetch(url, { ...options, method, headers, credentials: 'same-origin' })
  }
  await openSession()
  let response = await send()
  if (response.status === 401) {
    await openSession(true)
    response = await send()
  }
  return response
}

export async function request(path, options = {}) {
  const {
    method = 'GET',
    body,
    query,
    timeout = DEFAULT_TIMEOUT,
    signal,
    raw = false,
  } = options

  let url = `${BASE}${path}`
  if (query) {
    const params = new URLSearchParams()
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null && value !== '') params.set(key, value)
    }
    const qs = params.toString()
    if (qs) url += `?${qs}`
  }

  const upperMethod = String(method).toUpperCase()
  const mutating = !SAFE_METHODS.has(upperMethod)
  const headers = {}
  if (body) headers['Content-Type'] = 'application/json'
  if (mutating) headers[CLIENT_HEADER] = CLIENT_VALUE
  const payloadBody = body ? JSON.stringify(body) : undefined

  const perform = async () => {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), timeout)
    if (signal) signal.addEventListener('abort', () => controller.abort(), { once: true })
    try {
      return await fetch(url, {
        method: upperMethod,
        headers,
        body: payloadBody,
        signal: controller.signal,
        credentials: 'same-origin',
      })
    } catch (cause) {
      // 超时与断网都归到这里：给用户的行动指引是同一个（检查后端）
      throw new ApiError(
        cause?.name === 'AbortError' ? '请求超时' : '网络连接失败',
        { code: cause?.name === 'AbortError' ? 'TIMEOUT' : 'NETWORK' },
      )
    } finally {
      clearTimeout(timer)
    }
  }

  await openSession()
  let response = await perform()
  if (response.status === 401) {
    // 后端重启后进程级会话令牌会变化：重建会话并重试一次。
    await openSession(true)
    response = await perform()
  }

  if (raw) return response

  let payload = null
  try {
    payload = await response.json()
  } catch {
    payload = null
  }

  if (!response.ok || payload?.success === false) {
    throw new ApiError(payload?.error || `请求失败（HTTP ${response.status}）`, {
      code: payload?.code || `HTTP_${response.status}`,
      status: response.status,
      payload,
    })
  }
  return payload?.data ?? null
}

export const get = (path, options) => request(path, { ...options, method: 'GET' })
export const post = (path, body, options) => request(path, { ...options, method: 'POST', body })
export const put = (path, body, options) => request(path, { ...options, method: 'PUT', body })
