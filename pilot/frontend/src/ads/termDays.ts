import type { Page, Term, TermDay, TermDayStatus } from './model'

export type DayFilter = 'all' | TermDayStatus
export interface DayChoice {
  key: DayFilter
  label: string
  count: number
}
type Line = {kind:'day';key:string;row:TermDay} |
  {kind:'range';key:string;start:string;end:string;count:number;firstSeen:string}

const DAY = 86_400_000
const statuses: TermDayStatus[]=['active','zero_activity','before_first_seen','missing_report']
const metrics = ['impressions','clicks','spend','orders','sales'] as const
const exported = [...metrics,'ctr','cpc','cvr','acos','roas'] as const

export function dailyStatus(row:TermDay) {
  switch (row.status) {
    case 'active': return row.intraday?'盘中有触发':'有触发'
    case 'before_first_seen': return '首次出现于 '+row.first_seen_day
    case 'zero_activity': return row.intraday?'今日盘中暂无':'当日无触发'
    case 'missing_report': return row.missing_reason==='unverified_group'?'归属待核':'报表待补采'
  }
}

function validDay(day:unknown):day is string {
  return typeof day==='string' && /^\d{4}-\d{2}-\d{2}$/.test(day) &&
    Number.isFinite(Date.parse(day)) && new Date(day).toISOString().slice(0,10)===day
}

function validRow(row:Term,first:string):row is TermDay {
  const item=row as Partial<TermDay>
  if (!validDay(item.day) || !item.status || !statuses.includes(item.status) ||
      item.first_seen_day!==first || typeof item.intraday!=='boolean') return false
  if (item.status==='active') return item.day>=first
  if (item.acos!=null) return false
  if (item.status==='zero_activity') {
    return item.day>=first && metrics.every(key=>{
      const v=item[key]
      return v!=null && String(v).trim()!=='' && Number(v)===0
    })
  }
  return (item.status!=='before_first_seen' || item.day<first) && metrics.every(key=>item[key]==null)
}

/** Only a complete, descending, release-pinned response can support local filters and an all-days export. */
export function dailyCalendar(page:Page<Term>) {
  const calendar=page.calendar
  if (!calendar?.counts || !validDay(calendar.first_seen_day) || page.items.length!==page.total ||
      !page.total || page.total>366) return null
  const first=calendar.first_seen_day
  const rows:TermDay[]=[]
  const counts:Record<TermDayStatus,number>={active:0,zero_activity:0,before_first_seen:0,missing_report:0}
  let uncertain=0
  for (const item of page.items) {
    if (!validRow(item,first)) return null
    const latest=rows.at(-1)
    if (latest && Date.parse(latest.day)-Date.parse(item.day)!==DAY) return null
    counts[item.status]++
    if (item.status==='missing_report' && item.missing_reason==='unverified_group') uncertain++
    rows.push(item)
  }
  if (statuses.some(k=>counts[k]!==calendar.counts[k])) return null
  const choices:DayChoice[]=[
    {key:'all',label:'全部 '+rows.length+' 天',count:rows.length},
    {key:'active',label:'有触发 '+counts.active+' 天',count:counts.active},
    {key:'zero_activity',label:'无触发(0) '+counts.zero_activity+' 天',count:counts.zero_activity},
    {key:'before_first_seen',label:'首次出现前 '+counts.before_first_seen+' 天',count:counts.before_first_seen},
  ]
  if (counts.missing_report) {
    const missing=counts.missing_report-uncertain
    const label=[missing?'缺报表 '+missing+' 天':'',uncertain?'归属待核 '+uncertain+' 天':''].filter(Boolean).join(' · ')
    choices.push({key:'missing_report',label,count:counts.missing_report})
  }
  return {first,rows,choices}
}

export function selectedDays(rows:TermDay[],status:DayFilter) {
  return status==='all'?rows:rows.filter(d=>d.status===status)
}

/** Fold only adjacent Pacific dates. A missing report between two runs remains a visible boundary. */
export function dailyLines(rows:TermDay[],expanded:ReadonlySet<string>) {
  const result:Line[]=[]
  for (let i=0;i<rows.length;) {
    const row=rows[i]
    let end=i+1
    if (row.status==='before_first_seen' && row.first_seen_day) {
      while (end<rows.length && rows[end].status===row.status &&
             rows[end].first_seen_day===row.first_seen_day &&
             Date.parse(rows[end-1].day)-Date.parse(rows[end].day)===DAY) end++
      if (end>i+1) {
        const start=rows[end-1].day
        const key=start+'/'+row.day
        result.push({kind:'range',key,start,end:row.day,count:end-i,firstSeen:row.first_seen_day})
        if (!expanded.has(key)) {i=end;continue}
      }
    }
    while (i<end) {
      const item=rows[i++]
      result.push({kind:'day',key:item.day,row:item})
    }
  }
  return result
}

/** Never let an earlier displayed set be exported under a new term, classification or metric snapshot. */
export function sameDays(expected:TermDay[],page:Page<Term>) {
  if (!expected.length || expected.length!==page.total || page.items.length!==expected.length) return false
  return expected.every((row,i)=>{
    const other=page.items[i] as Partial<TermDay>
    return row.day===other.day && row.term===other.term && row.campaign_id===other.campaign_id &&
      row.group_id===other.group_id && row.status===other.status && row.intraday===other.intraday &&
      row.first_seen_day===other.first_seen_day && row.missing_reason===other.missing_reason &&
      row.status_label===other.status_label && exported.every(key=>row[key]===other[key])
  })
}
