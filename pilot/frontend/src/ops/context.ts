import { onScopeDispose, reactive, watch } from 'vue'
import { useAlerts } from '../alerts/store'
import { api, can, alertHash } from '../api'
import { dates, publishedRange, type Preset } from './calendar'
import {isReviewHash,reviewHash} from '../termsReview/review'
export { shift } from './calendar'

export type View = 'overview' | 'daily' | 'matrix' | 'ads' | 'terms' | 'alerts'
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
  review?:boolean
  reviewTerm?:string
  reviewQueue?:'todo'|'blocked'
  reviewSearch?:string
  reviewFromBrowse?:boolean
  fromReview?:boolean
  ad_type?: string
  day?: string
  alert?: string
  incidentId?: string
  fromIncident?: string
  termFocus?: string
  initialTerm?: string
  sceneRange?: [string,string]
  keyword?: string
  child_asin?: string
  parent_asin?: string
  campaign_id?: string
  campaign_name?: string
  group_id?: string
  group_name?: string
  focus?: 'timeline'
  budgetTimeline?: boolean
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
  { id:'alerts', name:'异常预警中心', tag:'', permission:'alerts:read' },
  { id: 'ads', name: '广告活动与分时', tag: '活动', permission: 'ads:read' },
  { id: 'terms', name: '搜索词与投放', tag: '词库', permission: 'terms:read' },
]
const range = reactive<DateRange>({ release_id: 0, start_date: '', end_date: '' })
const context = reactive<OpsContext>({
  release_id: 0, first_day: '', last_day: '', closed_through: '', today: '',
  published_at: '', server_time: '', store_id: '', ad_types: [],
})
const state = reactive({
  context, range, view: 'overview' as View, selection: {} as Selection, preset: '7d' as Preset,
  get reviewing(): boolean { return this.view==='terms' && this.selection.review===true },
  get rollover(): boolean { return context.last_day < context.today },
  get awaitingToday(): boolean { return this.rollover && this.preset === 'today' },
  ready: false, elapsed: 0, categoryLabel: '', key: 0, navigate, setCategory, setRange, setPreset, refresh,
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
  const id = state.view==='alerts'?state.selection.incidentId:undefined
  const hash=state.reviewing?reviewHash:'#'+state.view+(id&&/^[a-f0-9]{32}$/.test(id)?'/'+id:'')
  if (push) history.pushState({ ops: n }, '', hash)
  else history.replaceState({ ops: n }, '', hash)
}
export function selectAlert(id?:string) {
  if(!state.ready)return
  state.selection.incidentId=id
  remember(false)
}
export function validRange(first: string, last: string, preset:Preset='custom') {
  // The full current year can include 29 February. Rolling and custom ranges stay at 365.
  return dates(first, last) >= 1 && dates(first, last) <= (preset==='year' ? 366 : 365) &&
    first >= context.first_day && last <= context.last_day
}
export function allowed(view: View) {
  if(view==='alerts')return useAlerts().read
  return views.some(item => item.id === view && can(item.permission))
}
export function currentView() {
  if (alertHash())return 'alerts'
  // Old advertising bookmarks may include a stale attribution query after the hash.
  const requested = location.hash.slice(1).replace(/^(ads|terms)\?.*$/, '$1')
  return views.find(item => item.id === requested)?.id ??
    views.find(item => can(item.permission))?.id ?? 'overview'
}
export function previous() {
  if (!state.ready || location.hash === '#main') return
  const old = historyMap.get(history.state?.ops)
  const view = currentView()
  if (old && old.view === view && (view!=='terms'||!!old.selection.review===isReviewHash(location.hash))) {
    Object.assign(range, old.range, {release_id:context.release_id})
    if (!old.range.category) delete range.category
    state.preset = old.preset
    if(old.preset!=='custom') applyPreset(old.preset)
    state.selection = { ...old.selection }
    state.categoryLabel = old.category
  } else state.selection = isReviewHash(location.hash) ? {review:true} : {}
  if(view==='alerts')state.selection.incidentId=alertHash().split('/')[1]
  state.view = view
  state.key++
}
export function returnToIncident(){
  if(!state.ready||!state.selection.fromIncident)return
  // A scene is pushed only by navigate(). Its preceding history entry owns the drawer and report range.
  const here=historyMap.get(history.state?.ops)
  if(here?.selection.fromIncident===state.selection.fromIncident)history.back()
  else selectAlert(state.selection.fromIncident)
}
function navigate(view: View, selection: Selection = {}) {
  if (!allowed(view)) return
  remember(false)
  state.view = view
  state.selection = { ...selection }
  if(!selection.review&&(selection.fromIncident||selection.fromReview&&selection.sceneRange)){
    delete range.category
    state.categoryLabel=''
  }
  if(selection.sceneRange&&validRange(...selection.sceneRange)) {
    range.start_date=selection.sceneRange[0]
    range.end_date=selection.sceneRange[1]
    state.preset='custom'
  } else if (selection.day && validRange(selection.day, selection.day)) {
    range.start_date = range.end_date = selection.day
    state.preset = 'custom'
  }
  state.key++
  remember(true)
  document.getElementById('main')?.focus({ preventScroll: true })
  window.scrollTo({ top: 0 })
}
function setRange(start: string, end: string) {
  if (!validRange(start, end)) return
  range.start_date = start
  range.end_date = end
  state.preset = 'custom'
  remember(false)
}
function setCategory(id: string | null, label?: string) {
  if (id) range.category = id
  else delete range.category
  state.categoryLabel = label || id || ''
  remember(false)
}
function applyPreset(key:Exclude<Preset,'custom'>) {
  const {start,end}=publishedRange(key,context)
  range.start_date=start
  range.end_date=end
  state.preset=key
}
function setPreset(key:Exclude<Preset,'custom'>) {
  applyPreset(key)
  remember(false)
}
function apply(data:OpsContext) {
  const first = !state.ready
  const calendar = first || context.today!==data.today || context.first_day!==data.first_day ||
    context.closed_through!==data.closed_through || context.last_day!==data.last_day
  if (!first && !calendar && data.release_id===context.release_id) {
    // A heartbeat must not invalidate active paging tokens, searches or reports.
    context.today=data.today
    context.server_time=data.server_time
    return
  }
  Object.assign(context,data)
  if(first){
    state.view=currentView()
    if(isReviewHash(location.hash))state.selection={review:true}
    if(state.view==='alerts')state.selection.incidentId=alertHash().split('/')[1]
  }
  if(calendar && state.preset!=='custom') applyPreset(state.preset)
  range.release_id = data.release_id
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
