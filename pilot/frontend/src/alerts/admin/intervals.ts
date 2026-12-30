export type Mode='week'|'day'|'date'
export type PlanField='budget'|'state'|'bid'
export type Selection={mask:number;date?:string;start:number;end:number}
export type Interval=Selection&{action:'fixed'|'enable'|'pause'|'percent'|'base';value?:number;cap?:number}
export type PlanSummary={manual?:boolean;last_action?:string|null;plan_key:string;name:string;field:PlanField;bound:number;revision:number;summary:string;observed_day:string}
export type Activity={campaign_id:string;campaign_name:string;baseline:number|string|null;observed_day:string}
export type Plan=PlanSummary&{
  start_date:string
  end_date:string|null
  intervals:Interval[]
  bindings:Activity[]
  history:{at:string;text:string}[]
}
export type HistoryPoint={day:string;time:string;week:number;hour:number;text:string}
export type Preview={total:number;items:{
  day:string;at:string;campaign_id:string;expected:string;action:Interval['action'];uncertain:boolean;at_utc:string|null
}[]}
export const fields={budget:'分时日预算',state:'分时启停',bid:'分时竞价 · 仅预演'}
export const days=['周一','周二','周三','周四','周五','周六','周日']
const pad=(value:number)=>String(value).padStart(2,'0')
export const time=(min:number)=>pad(Math.floor(min/60))+':'+pad(min%60)
export const dayIndex=(date:string)=>(new Date(date+'T12:00:00Z').getUTCDay()+6)%7
export function span(row:Selection){
  const label=row.date||(row.mask===127?'每天':days.filter((_,index)=>row.mask&(1<<index)).join('、'))
  return label+' '+time(row.start)+'–'+time(row.end)
}
export function action(row:Interval){
  if(row.action==='fixed')return '日预算 $'+row.value
  if(row.action==='pause')return '暂停投放'
  if(row.action==='enable')return '开启投放'
  if(row.action==='percent')return ((row.value??0)>=0?'提高':'降低')+Math.abs(row.value??0)+'%'+
    (row.cap?' · 最高 $'+row.cap:'')
  return '按原设置核对'
}
export function readable(value:string|number|null|undefined){
  if(value==null||value==='')return '待同步'
  const raw=String(value)
  const words:Record<string,string>={PAUSED:'已暂停',ENABLED:'投放中',ARCHIVED:'已归档'}
  return raw.replace(/\b(PAUSED|ENABLED|ARCHIVED)\b/gi,code=>words[code.toUpperCase()])
}
const pacific=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',hourCycle:'h23'})
export function historyPoints(history:Plan['history']){
  const points:HistoryPoint[]=[]
  for(const item of history){
    const instant=Date.parse(item.at)
    if(!Number.isFinite(instant))continue
    const stamp=pacific.format(instant)
    const day=stamp.slice(0,10)
    points.push({day,time:stamp.slice(11),week:dayIndex(day),hour:Number(stamp.slice(11,13)),text:readable(item.text)})
  }
  return points
}

// Each calendar override replaces a complete local day. Its first edit starts from the
// effective weekly plan, so clearing one cell cannot erase an unrelated time range.
export function effective(rows:Interval[],week:number,date=''){
  if(date){
    const special=rows.filter(r=>r.date===date)
    if(special.length)return special
  }
  return rows.filter(r=>!r.date&&(r.mask&(1<<week)))
}
const identity=(r:Interval)=>[r.action,r.value,r.cap].join(':')
function merge(rows:Interval[]){
  const result:Interval[]=[]
  for(const row of rows.sort((a,b)=>a.start-b.start)){
    const prev=result[result.length-1]
    if(prev&&prev.end===row.start&&identity(row)===identity(prev))prev.end=row.end
    else result.push({...row})
  }
  return result
}
function update(rows:Interval[],next:Interval){
  const parts:Interval[]=[]
  for(const row of rows){
    if(row.end<=next.start||row.start>=next.end)parts.push(row)
    else{
      if(row.start<next.start)parts.push({...row,end:next.start})
      if(row.end>next.end)parts.push({...row,start:next.end})
    }
  }
  if(next.action!=='base')parts.push(next)
  return merge(parts.filter(row=>row.action!=='base'))
}
export function apply(rows:Interval[],next:Interval){
  if(next.date){
    const perDate=update(effective(rows,dayIndex(next.date),next.date),next)
      .map(r=>({...r,date:next.date,mask:0}))
    const other=rows.filter(r=>r.date!==next.date)
    if(!perDate.length)return [...other,{...next,start:0,end:1440,action:'base'} as Interval]
    return [...other,...perDate]
  }
  const packed=new Map<string,Interval>()
  for(let d=0;d<7;d++){
    const mask=1<<d
    const current=effective(rows,d)
    const changed=next.mask&mask?update(current,next):current
    for(const row of changed){
      const key=[row.start,row.end,identity(row)].join('/')
      const prev=packed.get(key)
      packed.set(key,{...row,mask:(prev?.mask??0)|mask})
    }
  }
  return [...packed.values(),...rows.filter(r=>r.date)]
}
