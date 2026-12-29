import { onScopeDispose, reactive, watch } from 'vue'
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
let reading: {request:AbortController; promise:Promise<void>} | undefined
let serverClock: {time:number; at:number} | undefined
let waiting: OpsContext | undefined
const locks = new Set<symbol>()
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
  if (old && old.view === view &&
      validRange(old.range.start_date, old.range.end_date)) {
    Object.assign(range, old.range, {release_id:context.release_id})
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
export function presetRange(key: Exclude<Preset,'custom'>) {
  const { first_day, closed_through, today } = context
  const month = today.slice(0,7) + '-01'
  let end = closed_through
  let start = end
  switch (key) {
    case 'today': end = start = today; break
    case 'yesterday': end = start = shift(today,-1); break
    case 'lastMonth': end = shift(month,-1); start = end.slice(0,7)+'-01'; break
    case 'month': start = month; if (end < start) end = today; break
    case 'year': start = today.slice(0,4)+'-01-01'; if (end < start) end = today; break
    default: start = shift(end,1-parseInt(key,10))
  }
  if (start < first_day && end >= first_day) start = first_day
  if (dates(start,end) > 365) start = shift(end,-364)
  return {start,end}
}
function apply(data:OpsContext) {
  const first = !state.ready
  const calendar = first || context.closed_through!==data.closed_through || context.last_day!==data.last_day
  if (!first && !calendar && data.release_id===context.release_id) {
    // A heartbeat must not invalidate active paging tokens, searches or reports.
    context.today=data.today
    context.server_time=data.server_time
    return
  }
  Object.assign(context,data)
  if(first)state.view=currentView()
  if(calendar && state.preset!=='custom'){
    const next=presetRange(state.preset)
    if(validRange(next.start,next.end)){
      range.start_date=next.start
      range.end_date=next.end
    }
  }
  range.release_id = data.release_id
  if (!validRange(range.start_date, range.end_date)) {
    range.end_date = data.closed_through
    range.start_date = [shift(range.end_date, -6), data.first_day].sort()[1]
    state.preset = '7d'
  }
  state.ready = true
  if (first) state.key++
  remember(false)
}
export function serverNow() {
  return serverClock ? serverClock.time+Math.max(0, performance.now()-serverClock.at) : NaN
}
export function cancelContext() {
  reading?.request.abort()
  reading=undefined
  waiting=undefined
}
// Delay a new release while a form owns a revision or an export owns a signed cursor.
// Only the latest pending publication is applied. No edits or writes are replayed.
export function holdPublication(when:()=>boolean) {
  const key=Symbol()
  function release(){
    if(locks.delete(key) && !locks.size && waiting){
      const data=waiting
      waiting=undefined
      apply(data)
    }
  }
  watch(when,active=>{if(active)locks.add(key);else release()},{immediate:true,flush:'sync'})
  onScopeDispose(release)
}
export function publicationHeld(){return locks.size>0}
async function readContext(request:AbortController,minimum:number){
  const data=await api<OpsContext>('/api/v2/operations/context',{signal:request.signal})
  if(request.signal.aborted)return
  const time=Date.parse(data.server_time)
  if(!Number.isSafeInteger(data.release_id) || data.release_id<=0 ||
     data.release_id<Math.max(context.release_id,waiting?.release_id??0,minimum) ||
     !Number.isFinite(time) || !Number.isFinite(Date.parse(data.published_at)) ||
     (state.ready && data.store_id!==context.store_id)){
    throw new Error('更新信息暂时无法核实，请稍后再试。')
  }
  serverClock={time,at:performance.now()}
  state.elapsed=time-Date.now()
  if(state.ready && publicationHeld())waiting=data
  else apply(data)
}
async function refresh(minimum=0):Promise<void> {
  if(reading){
    // A manual result can arrive while a passive GET is returning the old release.
    const previous=reading
    await previous.promise
    if(previous.request.signal.aborted || Math.max(context.release_id,waiting?.release_id??0)>=minimum)return
    return refresh(minimum)
  }
  const request=new AbortController()
  const promise=readContext(request,minimum).finally(()=>{
    if(reading?.request===request)reading=undefined
  })
  reading={request,promise}
  return promise
}
export function useOps() { return state }
