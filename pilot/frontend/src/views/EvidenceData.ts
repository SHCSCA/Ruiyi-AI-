import { onScopeDispose, ref, shallowRef } from 'vue'
import { api, ApiError } from '../api'

interface Archive {
  day: string
  feed: 'sp' | 'brand'
  attempted_at: string
  issue: 'conflict' | 'incomplete'
  in_release: boolean
  files: { source: string; at: string; sha256: string }[]
}
export interface Ledger {
  release_id: number
  published_at: string
  first: string
  last: string
  closed_through: string
  parents: string[]
  archive: Archive[] | null
}
export interface Slice<T> { page: number; page_size: number; total: number; items: T[] }
export type Metrics = Record<string, number | string | null>
interface Side {
  received_at: string | null
  status: string
  rows: number | null
  values: Metrics | null
}
export interface GroupRow {
  group_name?:string|null
  campaign_name?:string|null
  campaign_id: string
  group_id: string
  shared: boolean
  product: Side
  terms: Side
  difference: Metrics
  reconciliation: { status: string }
}
export interface SourceReport extends GroupRow {
  window: number
  sources: (Side & {role: string})[]
  issues: {field: string; source: string; against: string; delta: number | string; versus_product?: number | string}[]
}
export interface Observation {
  id: string
  at: string
  state: string | null
  serving?: string | null
  asin?: string
  budget?: string | null
  strategy?: string | null
  bid?: string | null
  match?: string | null
  text?: string | null
  placements?: Metrics
}
export const layers = ['campaign', 'group', 'products', 'keywords', 'targets'] as const
export type Slot = {round: number; start: string} & Record<typeof layers[number], Observation[] | null>
export type Slots = Slice<Slot> & { evidence_id: string }
export const names: Record<string, string> = {
  sales: '广告销售额', orders: '订单', units: '件数', cost: '花费', clicks: '点击', impressions: '曝光',
  campaign: '活动', group: '广告组', products: '推广商品', product: '推广商品', terms: '原词',
  keyword: '关键词', target: '商品定向', keyword_terms: '关键词原词', target_terms: '商品定向原词',
  keywords: '关键词', targets: '商品定向', ready: '已收到', intraday: '盘中', empty: '已拉取 · 无数据',
  no_record: '本组无记录', unavailable: '待核实', missing: '未收到', different: '有差额',
  matched: '一致', empty_terms: '原词已拉取 · 无数据', no_group_terms: '本组无原词', incomplete: '缺少字段',
  terms_unavailable: '原词缺报', product_unavailable: '商品缺报',
  top: '首页顶部', rest: '搜索其余位置', productPage: '商品页', business: '企业购',
  enabled: '开启', paused: '暂停', archived: '已归档', disabled: '停用', active: '生效',
  ad_campaign_product_report: '推广商品', ad_campaign_report: '广告活动', ad_campaign_group_report: '广告组',
}
export const fields = ['cost', 'sales', 'orders', 'clicks', 'units', 'impressions']
export const label = (key?: string | null) => key ? names[key] ?? key : '—'
export const time = (stamp?: string | null) => stamp?.replace('T', ' ').replace(/\.\d+/, '') ?? '—'
export const version = (n: number) => 'F-' + (n - 1_000_000_000)

export function useEvidence<T>() {
  const data = shallowRef<T>()
  const busy = ref(false)
  const problem = ref('')
  const denied = ref(false)
  let active: AbortController | undefined
  function reset() {
    active?.abort()
    active = undefined
    data.value = undefined
    problem.value = ''
    denied.value = false
    busy.value = false
  }
  onScopeDispose(reset)
  async function load(path: string, params: Record<string, string | number>, init: RequestInit = {}) {
    reset()
    const task = new AbortController()
    active = task
    busy.value = true
    const search = new URLSearchParams()
    for (const [k, v] of Object.entries(params)) search.set(k, String(v))
    try {
      const result = await api<T>('/api/v2/admin/audit/evidence' + path + '?' + search, {
        ...init, signal: task.signal,
      })
      if (active === task) {
        data.value = result
        return result
      }
    } catch (error) {
      if (active !== task) return
      denied.value = error instanceof ApiError && error.status === 403
      problem.value = error instanceof Error ? error.message : '暂时无法核对原件。'
    } finally {
      if (active === task) busy.value = false
    }
  }
  return {data, busy, denied, problem, reset, load}
}
