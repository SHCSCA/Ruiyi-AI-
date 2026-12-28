export const root = '/api/v2/admin/audit'
export const edition = (id: number) => 'F-' + (id - 1_000_000_000)
export const shift = (date: string, days: number) =>
  new Date(Date.parse(date + 'T00:00:00Z') + days * 86_400_000).toISOString().slice(0, 10)

const clock = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'America/Los_Angeles', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
export const pacific = (value: string | null | undefined) => value ? clock.format(new Date(value)) : '—'

interface Field {
  key: string
  label: string
  unit: 'msku' | '%' | 'USD' | 'number'
  before: string | null
  after: string | null
}
export interface Checkpoint {
  checkpoint: number
  day: string
  run_day?: string
  planned_at?: string
  status: string
  checked_at: string | null
  from_id: number | null
  to_id: number | null
  net: { amount: string; spend: string; ad_sales_amount: string } | null
  changes: Array<{ parent_asin: string; child_asin: string; fields: Field[] }>
}
export interface Calendar {
  release_id: number
  latest_id: number
  published_at: string
  server_today: string
  closed_through: string
  first_business_day: string
  first_day: string
  last_day: string
  run_day?: string
  report_date?: string
  run_days?: string[]
  parents: string[]
  children: string[]
  pairs: Record<string, string[]>
  items: Checkpoint[]
}

export function fieldText(field: Field, value: string | null) {
  if (value == null) return '未返回'
  if (field.unit === 'msku') return value + ' 个 MSKU'
  return (field.unit === 'USD' ? '$' : '') + value + (field.unit === '%' ? '%' : '')
}

export const stateLabels: Record<string, string> = {
  queued: '等待采集', running: '复核中', preview: '差异待确认', confirmed: '已确认，等待发布',
  applied: '已修订', unchanged: '核对一致', cancelled: '已取消', failed: '复核未完成', expired: '预览已失效',
}
export interface Job {
  job_id: string
  parent_asin: string | null
  child_asin: string | null
  first_day: string
  last_day: string
  base_release_id: number
  result_release_id: number | null
  checked_days: number
  total_days: number
  state: string
  valid_until_pt?: string
  changes: Difference[]
  token: string | null
}
type Amount = string | number | string[] | null
interface Difference {
  child_asin: string
  day: string
  checked_at: string
  can_apply: boolean
  fields: Record<string, [Amount, Amount]>
}
export const fieldNames: Record<string, string> = {
  amount: '销售额', spend: '广告花费', ad_sales_amount: '广告销售额', order_items: '订单量', volume: '销量',
  ads_sp_cost: 'SP 花费', ads_sd_cost: 'SD 花费', shared_ads_sb_cost: 'SB 分摊花费',
  shared_ads_sbv_cost: 'SBV 分摊花费', acos: 'ACOS', tacos: 'TACOS', roas: 'ROAS', clicks: '点击',
  impressions: '曝光', ad_order_quantity: '广告订单', ads_sales_volume_quantity: '广告销量',
  natural_orders: '自然订单', direct_ad_sales: '直接广告销售额', b2b_amount: 'B2B 销售额',
  b2b_volume: 'B2B 销量', b2b_order_items: 'B2B 订单量', promotion_amount: '促销销售额',
  promotion_volume: '促销销量', promotion_order_items: '促销订单量', sessions_total: '会话数',
  sessions_browser: '浏览器会话数', sessions_mobile: '移动端会话数', page_views_total: '页面浏览量',
  page_views_browser: '浏览器浏览量', page_views_mobile: '移动端浏览量',
  unit_session_percentage: '商品会话转化率（原值）', volume_cvr: '销量转化率（原值）',
  ads_sp_sales: 'SP 销售额', ads_sd_sales: 'SD 销售额', shared_ads_sb_sales: 'SB 分摊销售额',
  shared_ads_sbv_sales: 'SBV 分摊销售额', ad_cvr: '广告转化率（原值）', ad_cpc: '广告 CPC',
  ad_ctr: '广告点击率（原值）', avg_customer_price: '客单价', seller_skus: 'MSKU',
}

// Keep the API's decimal strings, including changes below a cent.
export function amountText(key: string, value: Amount) {
  if (value === null) return '未返回'
  if (Array.isArray(value)) return value.length ? value.join('、') : '无'
  const raw = String(value)
  if (key === 'acos' || key === 'tacos') {
    const [whole, decimals = ''] = raw.replace(/^-/, '').split('.')
    const integer = (whole + decimals.padEnd(2, '0').slice(0, 2)).replace(/^0+(?=\d)/, '')
    const tail = decimals.slice(2).padEnd(2, '0')
    return (raw.startsWith('-') ? '−' : '') + integer + '.' + tail + '%'
  }
  return (key === 'spend' || /(amount|_cost|_sales|_price|_cpc)$/.test(key) ? '$' : '') + raw
}

export function validJob(job: Job, selected: string, calendar: Calendar) {
  const parent = calendar.parents.includes(selected)
  const members = parent ? calendar.pairs[selected] : [selected]
  const validId = /^[a-f0-9]{64}$/
  if (!members?.length || !validId.test(job.job_id) || !Object.hasOwn(stateLabels, job.state)
    || job.parent_asin !== (parent ? selected : null) || job.child_asin !== (parent ? null : selected)
    || !Array.isArray(job.changes) || !(job.first_day <= job.last_day && job.last_day < calendar.server_today)
    || !(job.total_days > 0 && job.total_days <= 365 && job.checked_days >= 0 && job.checked_days <= job.total_days)
    || job.last_day !== shift(job.first_day, job.total_days - 1)) return false
  if (job.state === 'preview' && (!validId.test(job.token ?? '') || !job.changes.length ||
    job.checked_days !== job.total_days || job.base_release_id > calendar.latest_id)) return false
  return job.changes.every(row => members.includes(row.child_asin) && row.day >= job.first_day &&
    row.day <= job.last_day && typeof row.can_apply === 'boolean' &&
    (!row.can_apply || row.day <= shift(calendar.server_today, -3)) && Object.keys(row.fields).length > 0 &&
    Object.entries(row.fields).every(([name, pair]) => Object.hasOwn(fieldNames, name) &&
      Array.isArray(pair) && pair.length === 2 && amountText(name, pair[0]) !== amountText(name, pair[1])))
}
