import { isBrand } from '../ops/adLabels.ts'

export type AdParameters = Record<string,string|number|null|undefined>

/** All operating reads, drill-downs and CSV cursors start from this same URL. */
export function endpoint(path:string, parameters:AdParameters) {
  if (!path) return ''
  const query = new URLSearchParams()
  for (const [key,value] of Object.entries(parameters)) {
    if (key!=='window' && value!=null && value!=='') query.set(key,String(value))
  }
  // A mixed list queries SP/SD at 7 days. The server keeps each brand row at 14.
  // Search terms, targetings and placement details always come from SP.
  const campaign = path==='campaigns' || path.endsWith('/timeline')
  const channel = campaign ? query.get('ad_type') : null
  query.set('window',channel && isBrand(channel)?'14':'7')
  return '/api/v2/ads/'+path+'?'+query
}
