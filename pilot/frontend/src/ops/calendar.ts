/** The server supplies the Pacific business date. Shift calendar days, never local hours. */
export type Preset = 'today' | 'yesterday' | '7d' | '30d' | 'month' | 'lastMonth' | 'year' | '365d' | 'custom'
export const shift = (day: string, delta: number) =>
  new Date(Date.parse(day + 'T00:00:00Z') + delta * 86400000).toISOString().slice(0, 10)
export const dates = (first: string, last: string) => Math.round((Date.parse(last) - Date.parse(first)) / 86400000) + 1

export function presetRange(key: Exclude<Preset, 'custom'>, today: string) {
  const month = today.slice(0,7) + '-01'
  switch (key) {
    case 'today': return {start:today, end:today}
    case 'yesterday': {
      const end = shift(today,-1)
      return {start:end, end}
    }
    case 'lastMonth': {
      const end = shift(month,-1)
      return {start:end.slice(0,7)+'-01', end}
    }
    case 'month': return {start:month, end:today}
    case 'year': return {start:today.slice(0,4)+'-01-01', end:today}
    default: return {start:shift(today,1-parseInt(key,10)), end:today}
  }
}
