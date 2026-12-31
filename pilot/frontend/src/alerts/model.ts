import type { BudgetEvidence } from './budget'
export type Queue = 'pending' | 'followup' | 'growth' | 'closed'
export type Action = 'resolved' | 'followup' | 'snoozed'
export interface Preferences {
  revision: number
  queue: Queue
  urgent_only: boolean
  parents: string[]
  quiet_start: string
  quiet_end: string
}
export interface Scene {
  parent_asin?: string
  child_asin?: string
  campaign_id?: string
  group_id?: string
  term?: string
  ad_type?: string
  keyword?: string
  start_date?: string
  end_date?: string
}
export interface Incident {
  public_id: string
  revision: number
  status: Action | 'pending' | 'revoked'
  severity: 'P0' | 'P1' | 'OPP'
  category: string
  rule: string
  parents: string[]
  product: string
  object: string
  title: string
  reason: string
  actual: string
  standard: string
  day: string
  updated_at: string
  group_key?: string
  member_count?: number
  scene: Scene
  budget_evidence?: BudgetEvidence
}
export type Counts = Record<Queue | 'urgent' | 'sync', number> & {
  budget_rising?: number
  budget_pending?: number
  budget_hourly_rising?: number
}
export interface AlertParent {
  asin: string
  name: string
  category: string
  child_count: number
}
export interface Summary {
  enabled: boolean
  capabilities: string[]
  revision: number
  counts: Counts
  items: Incident[]
  preferences: Preferences
  today: string
}
export interface HealthTarget {
  asin: string
  name: string
  detail: string
}
export interface AlertPage {
  revision: number
  counts: Counts
  items: Incident[]
  total: number
  page: number
  page_size: number
  health: {title: string;reason: string;at: string;count: number;targets: HealthTarget[];remaining: number}[]
}
export interface TrendPoint {
  day: string
  kind: Incident['severity'] | 'revoked' | 'normal' | 'missing'
  text: string
  result: string
}
export interface Detail extends Incident {
  trend: TrendPoint[]
  events: {at:string;text:string}[]
  groups: {id:string;name:string}[]
}
export const endpoint='/api/v2/alerts/'
export const statuses = {
  pending:'待处理', followup:'待复查', resolved:'已处理', snoozed:'7 天内不再提醒', revoked:'已自动撤销',
}
export const queues:Record<Queue,string> = {
  pending:'待处理', followup:'待复查', growth:'起量好词', closed:'已处理 / 静默',
}
export const categories:Record<string,string> = {
  budget:'预算消耗 / 异常暂停', efficiency:'ACOS / CPC 异常上涨', impression:'曝光骤降 / 零曝光',
  schedule:'分时策略异常', term:'搜索词花费浪费 / 好词', rank:'核心词掉出首页',
}
export const levels={P0:'紧急',P1:'一般提醒',OPP:'起量好词'}
export const tones={P0:'danger',P1:'warning',OPP:'success'}
export const grouped=(item:Incident) => !!item.group_key && Number(item.member_count)>1
export const eligible=(item:Incident) =>
  !grouped(item) && item.severity!=='OPP' && (item.status==='pending'||item.status==='followup')
const pacific = new Intl.DateTimeFormat('zh-CN',{
  timeZone:'America/Los_Angeles',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23',
})
export function stamp(value:string) {
  return Number.isFinite(Date.parse(value)) ? '美西 '+pacific.format(new Date(value)) : '时间待核对'
}
