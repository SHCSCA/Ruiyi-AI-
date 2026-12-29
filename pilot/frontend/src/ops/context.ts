import { reactive } from 'vue'
import { api, can } from '../api'

export type View = 'overview' | 'daily' | 'matrix' | 'ads' | 'terms'
export interface Entity {
  id: string
  label: string
  name?: string
  asin?: string
  parent_asin?: string
  child_asin?: string
  campaign_id?: string
  campaign_name?: string|null
  group_name?: string|null
  observed_day?: string|null
  has_activity?: boolean
  status?: string
  spend?: string | number | null
  finish?: string | null
  image?: string | boolean | null
}
export interface Selection {
  ad_type?: string
  day?: string
  alert?: string
  keyword?: string
  child_asin?: string
  parent_asin?: string
  campaign_id?: string
  campaign_name?: string
  group_id?: string
  group_name?: string
  focus?: 'timeline'
}
export interface OpsContext {
  ad_types: string[]
  release_id: number
  first_day: string
  last_day: string
  closed_through: string
  today: string
  published_at: string
  server_time: string
  store_id: string
}
export interface DateRange {
  start_date: string
  end_date: string
  release_id: number
  category?: string
}
export const views: { id: View; name: string; tag: string; permission: string }[] = [
  { id: 'overview', name: '经营总览', tag: '走势', permission: 'overview:read' },
  { id: 'daily', name: '运营日报', tag: '流水', permission: 'overview:read' },
  { id: 'matrix', name: '父子体归因矩阵', tag: '商品', permission: 'matrix:read' },
  { id: 'ads', name: '广告活动与分时', tag: '活动', permission: 'ads:read' },
  { id: 'terms', name: '搜索词与投放', tag: '词库', permission: 'terms:read' },
]
export const shift = (day: string, delta: number) =>
  new Date(Date.parse(day + 'T00:00:00Z') + delta * 86400000).toISOString().slice(0, 10)
export const dates = (first: string, last: string) => Math.round((Date.parse(last) - Date.parse(first)) / 86400000) + 1
export type Preset = 'today' | 'yesterday' | '7d' | '30d' | 'month' | 'lastMonth' | 'year' | '365d' | 'custom'
const range = reactive<DateRange>({ release_id: 0, start_date: '', end_date: '' })
const context = reactive<OpsContext>({
  release_id: 0, first_day: '', last_day: '', closed_through: '', today: '',
  published_at: '', server_time: '', store_id: '', ad_types: [],
})
const state = reactive({
  context, range, view: 'overview' as View, selection: {} as Selection, preset: '7d' as Preset,
  ready: false, elapsed: 0, categoryLabel: '', key: 0, navigate, setCategory, setRange, refresh,
})
let latest: AbortController | undefined
let memoryKey = Number.isSafeInteger(history.state?.ops) ? Number(history.state.ops) : 0
const historyMap = new Map<number, { view: View; range: DateRange; preset: Preset; selection: Selection; category: string }>()
function remember(push: boolean) {
  const n = !push && history.state?.ops ? history.state.ops as number : ++memoryKey
  historyMap.set(n, { view: state.view, range: { ...range }, preset: state.preset,
    selection: { ...state.selection }, category: state.categoryLabel })
  if (historyMap.size > 60) historyMap.delete(historyMap.keys().next().value!)
  if (push) history.pushState({ ops: n }, '', '#' + state.view)
  else history.replaceState({ ops: n }, '', '#' + state.view)
}
export function validRange(first: string, last: string) {
  return dates(first, last) >= 1 && dates(first, last) <= 365 &&
    first >= context.first_day && last <= context.last_day
}
export function allowed(view: View) {
  return views.some(item => item.id === view && can(item.permission))
}
export function currentView() {
  const requested = location.hash.slice(1)
  return views.find(item => item.id === requested)?.id ??
    views.find(item => can(item.permission))?.id ?? 'overview'
}
export function previous() {
  if (!state.ready || location.hash === '#main') return
  const old = historyMap.get(history.state?.ops)
  const view = currentView()
  if (old && old.view === view && old.range.release_id === context.release_id &&
      validRange(old.range.start_date, old.range.end_date)) {
    Object.assign(range, old.range)
    if (!old.range.category) delete range.category
    state.preset = old.preset
    state.selection = { ...old.selection }
    state.categoryLabel = old.category
  } else state.selection = {}
  state.view = view
  state.key++
}
function navigate(view: View, selection: Selection = {}) {
  if (!allowed(view)) return
  remember(false)
  state.view = view
  state.selection = { ...selection }
  if (selection.day && validRange(selection.day, selection.day)) {
    range.start_date = range.end_date = selection.day
    state.preset = 'custom'
  }
  state.key++
  remember(true)
  document.getElementById('main')?.focus({ preventScroll: true })
  window.scrollTo({ top: 0 })
}
function setRange(start: string, end: string, preset: Preset = 'custom') {
  if (!validRange(start, end)) return
  range.start_date = start
  range.end_date = end
  state.preset = preset
  remember(false)
}
function setCategory(id: string | null, label?: string) {
  if (id) range.category = id
  else delete range.category
  state.categoryLabel = label || id || ''
  remember(false)
}
export function cancelContext() { latest?.abort() }
async function refresh() {
  latest?.abort()
  const request = new AbortController()
  latest = request
  const data = await api<OpsContext>('/api/v2/operations/context', {signal: request.signal})
  if (request.signal.aborted) return
  const first = !state.ready
  Object.assign(context, data)
  state.elapsed = Date.parse(data.server_time) - Date.now()
  if (!Number.isFinite(state.elapsed)) state.elapsed = 0
  state.view = first ? currentView() : state.view
  range.release_id = data.release_id
  if (first || !validRange(range.start_date, range.end_date)) {
    range.end_date = data.closed_through
    range.start_date = [shift(range.end_date, -6), data.first_day].sort()[1]
    state.preset = '7d'
  }
  state.ready = true
  if (first) state.key++
  remember(false)
}
export function useOps() { return state }
