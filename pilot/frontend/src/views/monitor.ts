import { onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { api, ApiError } from '../api'

export const auditPath = '/api/v2/admin/audit'
export type Stamp = string | null
export interface Job {
  key: string
  name: string
  schedule: string
  heartbeat: {
    timer: string | null
    last_trigger: Stamp
    next_trigger: Stamp
    last_exit: Stamp
    success: boolean | null
  } | null
  proof: {
    expected: string[]
    received: string[]
    received_at: Stamp
    review_state?: string
    reviewed_days?: number
  } | null
}
interface Monitor {
  store_id: string
  observed: string
  release_id: number
  published: string
  jobs: Job[]
}
interface Contract {
  id: number
  name: string
  group: string
  status: string
  contract_verified: boolean
  catalog_only: boolean
  field_count: number
  first: Stamp
  last: Stamp
  batches: number
  observed: number
  empty: number
  partial: number
  extracted: number
  invalid: number
  quarantined: number
}
interface Rejection {
  code: number
  at: string
  reason: string
  page: number
}
export interface LogItem {
  part: string
  status: string
  receipt_state?: string
  received_at: Stamp
  rejection?: Rejection
  recovered_after_rejection?: Rejection
  latest_failed_refresh?: Rejection
}
export interface Receipts extends Monitor {
  first: string
  last: string
  log_day: string
  operations: {
    day: string
    as_of: string
    diagnostics: { count: number; first: Stamp; last: Stamp } | null
    items: LogItem[]
  } | null
  coverage: { verified: number; complete: boolean; version: string; as_of: string; items: Contract[] } | null
  supplement: {
    paused: boolean
    limited_at: Stamp
    blocked_until: Stamp
    last_request_at: Stamp
    retry_at: Stamp
    reason: string | null
    may_request: boolean
  } | null
}
export interface Capacity extends Monitor {
  database_bytes: number
  history: { limit_mib: number; remaining_bytes: number; state: string }
  disk: {
    total_bytes: number | null
    free_bytes: number | null
    remaining_bytes: number | null
    reserve_mib: number
    state: string
  }
  archive: { parents: number; children: number; counted_on: string; recorded_on: string }
  roster: { parents: number; children: number }
}

// The server always serializes dates in Pacific time, including the UTC offset.
export const stamp = (value: Stamp | undefined) => value ? value.slice(0, 19).replace('T', ' ') : '—'

export function useAuditRead<T>(route: 'receipts' | 'capacity') {
  const data = shallowRef<T>()
  const status = ref<'loading' | 'error' | 'forbidden'>('loading')
  const pending = ref(true)
  const issue = ref('')
  let controller: AbortController | undefined
  async function load(query = '') {
    controller?.abort()
    const request = new AbortController()
    controller = request
    pending.value = true
    status.value = 'loading'
    issue.value = ''
    try {
      const result = await api<T>(auditPath + '/' + route + query, { signal: request.signal })
      if (!request.signal.aborted) data.value = result
    } catch (error) {
      if (request.signal.aborted) return
      data.value = undefined
      status.value = error instanceof ApiError && error.status === 403 ? 'forbidden' : 'error'
      issue.value = error instanceof Error ? error.message : '暂时无法读取收件信息。'
    } finally {
      if (!request.signal.aborted) pending.value = false
    }
  }
  onMounted(() => load())
  onBeforeUnmount(() => controller?.abort())
  return { data, status, issue, load, pending }
}
