export interface TrendDay {
  day: string
  spend: number | null
  clicks: number | null
  cpc: number | null
  in_attribution_window: boolean
}

export interface DailyTrendProps {
  days: TrendDay[]
  avgCpc: number | null
  changePct: number | null
}

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' })
const pct = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, signDisplay: 'exceptZero' })
export const money = (n: number | null) => n === null ? '—' : usd.format(n)
export const shortDate = (iso: string) => iso.slice(5)
export function changeText(first: number, last: number, percent: number | null) {
  const delta = deltaText(last, first)
  if (delta === '持平' && !percent) return '较初期持平'
  const ratio = first > 0 && percent !== null && Number.isFinite(percent) ? pct.format(percent) + '%' : ''
  const text = delta === '持平' ? ratio : delta + (ratio ? ' (' + ratio + ')' : '')
  return '较初期 ' + (text || '持平')
}

export function deltaText(value: number | null, average: number | null) {
  if (value === null || average === null) return '—'
  const cents = Math.round(Math.abs(value - average) * 100 + 1e-9)
  if (!cents) return '持平'
  return (value > average ? '+' : '−') + money(cents / 100)
}

function valid(n: number | null): n is number {
  return n !== null && Number.isFinite(n) && n >= 0
}

function normalize(row: TrendDay) {
  const clicks = valid(row.clicks) ? row.clicks : null
  const spend = valid(row.spend) ? row.spend : null
  // Missing clicks or cost are not a zero CPC. Keep a reported zero when there were clicks.
  const cpc = clicks && spend !== null && valid(row.cpc) ? row.cpc : null
  return { ...row, clicks, spend, cpc }
}

function ceiling(value: number) {
  if (!value) return 1
  const unit = 10 ** Math.floor(Math.log10(value))
  const multiplier = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find(m => m * unit >= value)
  return (multiplier ?? 10) * unit
}

const ticks = new Intl.NumberFormat('en-US', { maximumFractionDigits: 3, notation: 'compact' })
const dollarTick = (n: number) => '$' + ticks.format(n)

interface Point { day: string; x: number; y: number | null }

function paths(points: Point[], baseline: number) {
  const curves: { line: string; area: string }[] = []
  let segment: Point[] = []
  function finish() {
    // A single valid day gets a marker only. Keep null days out of the area fill too.
    if (segment.length > 1) {
      const first = segment[0], last = segment[segment.length - 1]
      let line = 'M' + first.x + ' ' + first.y
      for (let i = 1; i < segment.length; i++) {
        const a = segment[i - 1], b = segment[i]
        const mid = (a.x + b.x) / 2
        line += ' C' + mid + ' ' + a.y + ',' + mid + ' ' + b.y + ',' + b.x + ' ' + b.y
      }
      curves.push({ line, area: line + ' L' + last.x + ' ' + baseline + ' H' + first.x + ' Z' })
    }
    segment = []
  }
  for (const p of points) {
    const prev = segment[segment.length - 1]
    // ISO date-only strings denote calendar days independent of the browser timezone.
    if (p.y === null || (prev && Date.parse(p.day) - Date.parse(prev.day) !== 86400000)) finish()
    if (p.y !== null) segment.push(p)
  }
  finish()
  return curves
}

export function dailyPlot(days: TrendDay[], avgCpc: number | null, width: number) {
  const rows = days.map(normalize)
  const average = valid(avgCpc) ? avgCpc : null
  const spendMax = ceiling(Math.max(0, ...rows.map(row => row.spend ?? 0)))
  const priceMax = ceiling(Math.max(average ?? 0, ...rows.map(row => row.cpc ?? 0)))
  const top = 23, height = Math.round(Math.max(144, Math.min(180, width * .36))), bottom = height - 24
  const plotHeight = bottom - top
  const grid = [1, .5, 0].map(r => ({
    y: bottom - r * plotHeight, left: dollarTick(spendMax * r), right: dollarTick(priceMax * r),
  }))
  const padding = (side: 'left' | 'right') => 8 + Math.max(...grid.map(t => t[side].length)) * 6.4
  const left = padding('left'), right = width - padding('right')
  const step = (right - left) / Math.max(1, rows.length)
  const barWidth = Math.min(18, step * .65)
  const y = (n: number, max: number) => bottom - n / max * plotHeight
  const points = rows.map((row, index) => ({
    ...row, index, x: left + (index + .5) * step,
    bar: row.spend ? y(row.spend, spendMax) : null,
    y: row.cpc === null ? null : y(row.cpc, priceMax),
  }))
  const recent = points.find(p => p.in_attribution_window)
  const paid = points.filter(p => p.bar !== null)
  return {
    width, height, left, right, top, bottom, plotHeight, step, barWidth, grid, points, paid,
    averageY: average === null ? null : y(average, priceMax),
    recentX: recent ? recent.x - step / 2 : null,
    curves: paths(points, bottom),
    initial: (paid[paid.length - 1] ?? points[points.length - 1])?.index ?? 0,
  }
}
