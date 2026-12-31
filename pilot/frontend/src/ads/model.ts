import type { DateRange, Entity, Selection } from '../ops/context'
import { adName } from '../ops/adLabels'
export { adName }

export type Amount = number | string | null | undefined
export interface Metric {
  has_activity?: boolean
  impressions?: Amount
  clicks?: Amount
  spend?: Amount
  orders?: Amount
  sales?: Amount
  ctr?: Amount
  cpc?: Amount
  cvr?: Amount
  acos?: Amount
  roas?: Amount
  over_target?: boolean|null
}
export type TermDayStatus = 'active'|'before_first_seen'|'zero_activity'|'missing_report'
export interface TermCalendar {
  first_seen_day:string|null
  counts:Record<TermDayStatus,number>
  intraday:string[]
}
export interface Page<T> {
  calendar?:TermCalendar
  release_id: number
  query_id?: string
  total: number
  page: number
  page_size: number
  items: T[]
  note?: string|null
  control_summary?:ControlSummary
}
export interface CampaignGroup extends Metric {
  last_day?: string
  observed_day?: string|null
  id: string
  campaign_id: string
  group_id: string
  name: string | null
  default_bid?: Amount
  bid?: Amount
  status?: string | null
  asins?: string[]
  shared?: boolean
}
export interface Campaign extends Metric {
  last_day?: string
  observed_day?: string|null
  portfolio_name?: string|null
  portfolio_id?: string|null
  has_timeline?: boolean
  campaign_id: string
  id: string
  name: string | null
  ad_type?: string
  method?: string
  budget_tool?: string | null
  template?: string | null
  base_budget?: Amount
  daily_budget?: Amount
  status?: string | null
  asins?: string[]
  groups: CampaignGroup[]
}
export interface Term extends Metric {
  masked_product?:boolean
  term: string
  campaign_id: string
  group_id: string
  campaign_name?: string | null
  group_name?: string | null
  child_asin?: string|null
  monitored?: boolean
  keyword_count?: number
  profile_revision?: number
  shared?: boolean
  day?: string
  status?: string
  match_type?: string|null
  target?: string|null
  asins?: string[]
  aba?: Amount
}
export interface TermDay extends Term {
  day:string
  status:TermDayStatus
  status_label:string
  first_seen_day:string|null
  intraday:boolean
  missing_reason?:'missing_report'|'unverified_group'|null
}
export interface Target extends Metric {
  text: string|null
  kind: string|null
  status: string|null
  match_type?: string|null
  bid?: Amount
  suggested_bid?: Amount
  aba?: Amount
  weekly?: Amount
  difficulty?: Amount
  level?: string|null
  source?: string|null
  effective_at?: string|null
  observed_at?: string|null
  created_at?: string|null
  bid_status?: string|null
  rank?: {
    organic:number|null
    advertising:number|null
    organic_page:number|null
    organic_page_rank:number|null
    ad_page:number|null
    ad_page_rank:number|null
    status?:string
  } | null
}
export type GroupRef = Pick<Term,'campaign_id'|'campaign_name'|'group_id'|'group_name'> & {term?:string}
export const campaignName=(row:GroupRef)=>adName(row.campaign_name,row.campaign_id,'广告活动')
export const groupName=(row:GroupRef)=>adName(row.group_name,row.group_id,'广告组')
export interface Seen {
  hour_issue?: 'negative_impressions'|null
  day: string
  release_id: number
  daily_budget?: Amount
  base_budget?: Amount
  template?: string|null
  recent_days?:string[]
  template_fields?:Record<string,Amount>
  budget: {hour:number;value:Amount;at?:string|null}[]
  items: (Metric & {hour:number;clock_issue?:string|null})[]
  events: {at:string;before:Amount;after:Amount;source?:string|null}[]
  note?: string|null
}
export interface Placement extends Metric {
  placement: string
  bid_modifier_pct?: Amount
  spend_share?: Amount
}
export interface ControlSummary {
  current_budget:string|null
  current_controller:string
  conflict_summary:string
  conflict_count:number
  attribution_summary:string
}
export interface Verification {
  source_label:string
  readback:'confirmed'|'unconfirmed'
  readback_at:string|null
  override:null|{at:string;source_label:string;after:string;duration_seconds:number;duration:string}
  conflict:boolean
  verify_status:'ok'|'warn'|'pending'
  verify_text:string
  followup_note:string
}
export interface Activity {
  verification?:Verification
  source?:string|null
  action: string
  at?: string|null
  object?: string|null
  before?: string|number|null
  after?: string|number|null
  raw_log_count?: number
  is_dedup_folded?: boolean
}
export type DrawerTab = 'hourly-performance'|'placements'|'timeline'
export interface Detail {
  campaign_id: string
  group_id?: string
  name: string
  group?: string
  ad_type?: string
  has_timeline?: boolean
  portfolio_name?: string|null
  parent_asin?: string
  child_asin?: string
  day?:string
  tab?: DrawerTab
}
export interface Filters {
  search: string
  method: string
  budget_tool: string
  status: string
  ad_type: string
  quick: string
  metrics: Record<string,string>
  sort: string
  order:'asc'|'desc'
}
export const emptyFilters = ():Filters => ({
  search:'',method:'',budget_tool:'',status:'',ad_type:'',quick:'',metrics:{},sort:'spend',order:'desc',
})
export function changed(v:Filters) {
  return !!(v.search||v.method||v.budget_tool||v.status||v.ad_type||v.quick||
    Object.keys(v.metrics).length||v.sort!=='spend'||v.order!=='desc')
}
export const sortFields={
  spend:'花费',orders:'订单',sales:'销售额',clicks:'点击',acos:'ACOS',roas:'ROAS',
  impressions:'曝光',ctr:'CTR',cpc:'CPC',cvr:'CVR',name:'名称',
}
export const campaignSort={...sortFields,daily_budget:'日预算',base_budget:'基准预算'}
export const targetSort={...sortFields,bid:'当前竞价',suggested_bid:'西柚建议竞价',aba:'ABA',weekly:'周搜索量',difficulty:'竞争难度'}
export function sortBy(filters:Filters,sort:string):Filters {
  return {...filters,sort,order:filters.sort===sort && filters.order==='desc'?'asc':'desc'}
}
export function args(filters:Filters, range:DateRange, selected:Selection) {
  const {metrics,search,...fixed} = filters
  return {...range,...fixed,...metrics,search:search.trim(),...productParams(selected)}
}
export function productParams(selected:Selection) {
  return { parent_asin:selected.parent_asin, child_asin:selected.child_asin }
}
export function setProduct(item:Entity|null):Selection {
  return item ? {parent_asin:item.parent_asin,child_asin:item.child_asin} : {}
}
export const original = (v: Amount) => v != null && v !== '' && Number.isFinite(Number(v))
export const number = (v: Amount, decimals=0) => original(v)
  ? Number(v).toLocaleString('en-US',{minimumFractionDigits:decimals,maximumFractionDigits:decimals}) : '—'
export const usd = (v: Amount) => original(v) ? '$'+number(v,2) : '—'
export const pct = (v: Amount) => original(v) ? number(v,2)+'%' : '—'
export const display:Record<string,string> = {
  SP:'商品推广',SB:'品牌广告',SBV:'品牌视频',SD:'展示广告',
  ENABLED:'投放中',PAUSED:'已暂停',ARCHIVED:'已归档',DISABLED:'已停用',ACTIVE:'生效中',
  MANUAL_KW:'手动关键词',MANUAL_ASIN:'手动商品定向',AUTO:'自动投放',MANUAL:'手动投放',
  TIMING:'分时预算',BID:'分时调价',RULE:'自动规则',
  EXACT:'精准匹配',BROAD:'广泛匹配',PHRASE:'词组匹配',PRODUCT:'商品定向',KEYWORD:'关键词',
  NEG_EXACT:'精准否定',NEG_PHRASE:'词组否定',NEG_ASIN:'否定商品',ASIN:'商品 ASIN',
  CAMPAIGN:'活动级',AD_GROUP:'广告组级',GROUP:'广告组级',
  READY:'已收齐',EMPTY:'无记录（已收件）',NO_RECORD:'无记录',MISSING:'缺少报表',INTRADAY:'盘中',
  UNAVAILABLE:'暂无可用数据',UNVERIFIED:'待核对',PARTIAL:'部分可用',EMPTY_TERMS:'无记录（已收件）',
  NO_GROUP_TERMS:'本组无原词',TERMS_UNAVAILABLE:'缺少原词',OBSERVED:'已观测',
}
export function label(value:string | null | undefined) {
  if (!value || typeof value!=='string') return '—'
  return display[value.toUpperCase()] || (/[\u3400-\u9fff]/.test(value) ? value : '待核实')
}
export function stamp(value:string | null | undefined) {
  if (!value) return '—'
  if (value.length<=10) return value
  const time=Date.parse(value)
  if (Number.isNaN(time) || !/(Z|[+-]\d\d:\d\d)$/.test(value)) return value.replace('T',' ')
  return formatter.format(time)
}
const formatter = new Intl.DateTimeFormat('sv-SE',{
  timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23',
})
