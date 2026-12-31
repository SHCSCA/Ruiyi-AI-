/** All values come from the two observations bound to this specific alert. */
export interface Observation {
  at:string
  spend:string|null
  budget:string|null
  ratio:string|null
}
export interface Change {
  at:string
  source_label:string
  action:string
  before:string|null
  after:string|null
  in_gap:boolean
  verify_status:'ok'|'warn'|'pending'
  verify_text:string
}
export interface BudgetEvidence {
  cause_type:'budget_drop'|'spend_rising'|'both'|'spend_flat'|'incomplete'
  prev:Observation|null
  curr:Observation|null
  spend_delta:string|null
  budget_delta:string|null
  verdict_title:string
  verdict_body:string
  next_step:string
  window_label:string
  changes_restricted:boolean
  mid_changes?:Change[]
  schedule_note?:string
}

export const causeLabel={
  budget_drop:'预算下调所致 · 花费未增',
  spend_rising:'持续消耗中',
  both:'花费上涨 · 预算下调',
  spend_flat:'花费已停止增长',
  incomplete:'依据待补齐',
} as const
export const causeTone={
  budget_drop:'warning',spend_rising:'danger',both:'danger',spend_flat:'info',incomplete:'',
} as const

// Keep server decimals as strings. Even a sub-cent change must not render as zero.
export function direction(value?:string|null){
  if(!value || !/^-?\d+(?:\.\d+)?$/.test(value))return null
  if(!/[1-9]/.test(value))return 0
  return value.startsWith('-')?-1:1
}
export function money(value?:string|null,signed=false){
  const sign=direction(value)
  if(!value||sign===null)return '—'
  const [whole,part='']=value.replace(/^-/,'').split('.')
  const prefix=sign<0?'−':signed&&sign>0?'+':''
  return prefix+'$'+whole+'.'+part.replace(/0+$/,'').padEnd(2,'0')
}
export function budgetShift(value:string|null){
  const sign=direction(value)
  if(sign===null)return ''
  if(!sign)return '无变动'
  return (sign<0?'下调 ':'上调 ')+money(value?.replace(/^-/,''))
}

const clock=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles',month:'2-digit',day:'2-digit',
  hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'})
export function observedTime(value?:string|null){
  if(!value || !/(Z|[+-]\d\d:\d\d)$/.test(value)||!Number.isFinite(Date.parse(value)))return '时间待核对'
  const instant=Date.parse(value)
  const parts=Object.fromEntries(clock.formatToParts(instant).map(p=>[p.type,p.value]))
  const label='美西 '+parts.month+'/'+parts.day+' '+parts.hour+':'+parts.minute+':'+parts.second
  // The fall-back hour occurs twice. Keep the two observations distinguishable.
  if(parts.hour==='01'){
    const local=clock.format(instant)
    if(clock.format(instant+3600000)===local)return label+'（夏令时）'
    if(clock.format(instant-3600000)===local)return label+'（冬令时）'
  }
  return label
}
