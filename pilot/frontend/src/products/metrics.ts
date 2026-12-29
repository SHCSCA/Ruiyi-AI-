export const labels = {
  sales: '销售额', orders: '订单量', units: '销量', sessions: '会话数', page_views: '页面浏览量',
  cvr: '订单转化率', volume_cvr: '销量转化率', spend: '广告花费', ad_sales: '广告销售额',
  ad_orders: '广告订单', ad_units: '广告销量', impressions: '曝光', clicks: '点击',
  ctr: '点击率', cpc: 'CPC', ad_cvr: '广告转化率', acos: 'ACOS', tacos: 'TACOS', roas: 'ROAS',
  natural_orders: '自然订单', natural_share: '自然占比', stock: 'FBA 可售', dos: '可售天数',
}
export type Field = keyof typeof labels
export type Value = string | number | null | undefined
export type Metrics = Partial<Record<Field, Value>> & { reason?: string | null }
export const allFields = Object.keys(labels) as Field[]
export const alerts = {
  over_acos: '超目标 ACOS', high_spend: '高花费零单', no_orders: '有花费无广告单',
}
export type Alert = keyof typeof alerts
export const categories: Record<string, string> = {
  shower: '淋浴', faucet: '龙头', tub: '浴缸', unclassified: '未分类',
}
export const categoryLabel = (code: string | null | undefined) => categories[code ?? ''] ?? '未分类'
export const tendencies: Field[] = ['spend', 'cpc', 'acos', 'tacos']
export function numberOf(value: Value): number | null {
  if (value == null || String(value).trim() === '') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}
const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' })
const precise = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const compact = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })
const dollars: Field[] = ['sales', 'ad_sales', 'spend', 'cpc']
const ratios: Field[] = ['acos', 'tacos', 'ctr', 'cvr', 'volume_cvr', 'ad_cvr', 'natural_share']
/** Keep raw product values in the report. Only the chart can draw a zero-denominator point. */
export function valueFor(field: Field, metrics?: Metrics | null) {
  if (field==='acos' && numberOf(metrics?.ad_sales)===0 && (numberOf(metrics?.spend)??0)>0) return null
  return metrics?.[field]
}
export function format(key: Field, value: Value) {
  const n = numberOf(value)
  if (n === null) return '—'
  if (dollars.includes(key)) return usd.format(n)
  if (ratios.includes(key)) return precise.format(n) + '%'
  if (key === 'roas') return precise.format(n)
  return compact.format(n)
}
export function change(field: Field, value: Value, base: Value) {
  const now = numberOf(value), prev = numberOf(base)
  if (prev == null || now == null) return null
  if (ratios.includes(field)) return now - prev
  return prev <= 0 ? null : (now - prev) * 100 / prev
}
export function sign(value: Value) {
  const n = numberOf(value)
  if (n === null) return '—'
  const rounded = +n.toFixed(2)
  return (rounded > 0 ? '+' : '') + precise.format(rounded || 0) + '%'
}
export function tone(field: Field, value: Value) {
  const n = numberOf(value)
  if (n == null || +n.toFixed(2) === 0) return ''
  return (n > 0) !== tendencies.includes(field) ? 'better' : 'worse'
}
export function missing(metrics: Metrics, field: Field) {
  if (numberOf(valueFor(field,metrics)) !== null) return labels[field]
  if (field==='acos' && numberOf(metrics.ad_sales)===0) return '广告销售额为 $0.00，无法计算 ACOS'
  if (['sessions', 'page_views', 'cvr', 'volume_cvr'].includes(field) && metrics.reason)
    return metrics.reason.includes('凭证')?'该日期的父体流量尚未核实':metrics.reason
  if (['stock', 'dos'].includes(field)) return '期末没有可核实的库存数据'
  if (ratios.includes(field) || field === 'roas' || field === 'cpc') return '原值未返回或计算依据不足'
  return '数据不完整或未返回'
}
export interface Report<Row> {
  start_date: string; end_date: string; release_id: number; query_id: string
  summary: Metrics; total: number; page: number; page_size: number
  items: Row[]
}
export interface Product {
  parent_asin: string
  child_asin: string | null
  keyword_count?: number
  title: string | null
  finish: string | null
  category: string
  profile_revision: number
  category_revision: number
  target_acos: Value
  subtotal: boolean
  metrics: Metrics
  children?: Product[]
}
export interface Point {
  day: string; previous_day: string | null
  metrics: Metrics; previous: Metrics | null
  rolling: boolean
}
export interface Trend extends Report<Point> {
  brand_reference?: {
    sp_spend: Value
    brand_spend: Value
    sd_spend: Value
    portfolio_spend: Value
    coverage: {sp:number; brand:number; sd:number}
    full_scope: boolean
    unassigned: boolean
    coverage_days: number
    days: number
  } | null
  previous: Metrics | null
  alerts: Record<Alert, number | null>
  highlights?: (Product & { alert: Alert })[]
  categories?: { category: string; metrics: Metrics }[]
}
export interface Period {
  start_date: string; end_date: string
  compare_start: string; compare_end: string
  metrics: Metrics; baseline: Metrics | null; delta: Metrics | null
}
