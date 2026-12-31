import { shallowRef } from 'vue'
import { reviewHash } from './termsReview/review'

export interface Session {
  user: { username: string; role: string; role_name?: string; role_code?: string }
  menus: string[]
  permissions: string[]
  csrf_token: string
  auth_version: number
}

export const session = shallowRef<Session | null>(null)
export const can = (code: string) => session.value?.permissions.includes(code) ?? false
export const hasMenu = (url: string) => session.value?.menus.includes(url) ?? false
const alertLink = /^#alerts(?:\/[a-f0-9]{32})?$/
export function alertHash(){return alertLink.test(location.hash)?location.hash:''}
export function signInPath(){
  const target=location.hash===reviewHash?reviewHash:alertHash()
  return location.pathname==='/workbench-next'&&target
    ? '/login?next=/workbench-next'+target : '/login'
}
export function destination() {
  const next = new URLSearchParams(location.search).get('next')
  if (next==='/workbench-next' && hasMenu(next) && location.hash===reviewHash && can('terms:read')) return next+reviewHash
  if (next === '/workbench-next' && hasMenu(next) && alertHash()) return next + alertHash()
  if (next === '/admin/rbac' && hasMenu(next)) {
    return next + (['#roles', '#logs', '#users'].includes(location.hash) ? location.hash : '')
  }
  if (next && ['/workbench', '/workbench-next', '/admin/audit'].includes(next) && hasMenu(next)) return next
  return '/workbench-next'
}

export class ApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message)
    this.name = 'ApiError'
  }
}

function reason(payload: unknown, status: number) {
  if (payload && typeof payload === 'object') {
    const fields = payload as Record<string, unknown>
    for (const item of [fields.detail, fields.message]) {
      if (typeof item === 'string' && item.trim()) return item
    }
  }
  const texts: Record<number, string> = {
    401: '登录状态已失效，请重新登录。',
    403: '当前账号没有执行此操作的权限。',
    409: '数据已更新，请重新加载后核对。',
    422: '请核对提交的内容。',
    429: '请求过于频繁，请稍后再试。',
  }
  return texts[status] ?? '服务暂时不可用，请稍后重试。'
}

/** Same-origin only. Never retry writes or persist responses or authentication material. */
export async function api<T>(url: string, options: RequestInit = {}): Promise<T> {
  const target = new URL(url, location.origin)
  if (target.origin !== location.origin || !target.pathname.startsWith('/api/v2/')) {
    throw new ApiError(403, '仅可访问当前工作台的接口。')
  }
  const method = (options.method ?? 'GET').toUpperCase()
  const headers = new Headers(options.headers)
  headers.set('Accept', 'application/json')
  const write = !['GET', 'HEAD'].includes(method)
  const auth = session.value
  if (write && target.pathname !== '/api/v2/auth/login') {
    if (!auth?.csrf_token) throw new ApiError(401, reason(null, 401))
    headers.set('X-CSRF-Token', auth.csrf_token)
  }
  if (typeof options.body === 'string' && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const controller = new AbortController()
  const abort = () => controller.abort()
  // The separately authorized, rate-limited supplement may take up to 210 seconds.
  const supplement = target.pathname === '/api/v2/admin/audit/supplement' && method === 'POST'
  const today = target.pathname === '/api/v2/operations/refresh-today' && method === 'POST'
  const operations = !write && !/^\/api\/v2\/(admin|auth)\//.test(target.pathname)
  const timeout = window.setTimeout(abort, today ? 150_000 : supplement ? 225_000 : operations ? 120_000 : 45_000)
  if (options.signal?.aborted) abort()
  options.signal?.addEventListener('abort', abort, { once: true })
  try {
    const res = await fetch(target, {
      ...options, method, headers, signal: controller.signal, cache: 'no-store',
      credentials: 'same-origin', mode: 'same-origin', referrerPolicy: 'same-origin', redirect: 'error',
    })
    if (res.status === 401 && auth && session.value === auth && target.pathname !== '/api/v2/auth/login') {
      session.value = null
      location.replace(signInPath())
    }
    if (res.status === 204) return undefined as T
    const json = res.headers.get('content-type')?.toLowerCase().includes('application/json')
    const data: unknown = json ? await res.json() : null
    if (!res.ok) throw new ApiError(res.status, reason(data, res.status))
    if (!json) throw new ApiError(502, '响应格式异常，请重新加载。')
    return data as T
  } catch (error) {
    if (error instanceof ApiError || options.signal?.aborted) throw error
    const problem = controller.signal.aborted ? '请求超时。' : '无法读取服务响应。'
    throw new ApiError(0, problem + (write ? '请先核对操作结果，避免重复提交。' : '请检查网络后重试。'))
  } finally {
    window.clearTimeout(timeout)
    options.signal?.removeEventListener('abort', abort)
  }
}

export function acceptSession(data: Session) {
  if (!data?.user?.username || !data.csrf_token || !Array.isArray(data.menus) || !Array.isArray(data.permissions)) {
    throw new ApiError(502, '无法获取有效的账号权限，请重新登录。')
  }
  session.value = data
}
