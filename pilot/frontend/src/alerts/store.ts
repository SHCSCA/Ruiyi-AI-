import { computed, reactive, shallowRef } from 'vue'
import { api, ApiError, session } from '../api'
import { endpoint, type Summary } from './model'

const summary=shallowRef<Summary>()
const has=(kind:string)=>!!(summary.value?.enabled && summary.value.capabilities?.includes('alerts:'+kind))
const center=reactive({
  ready:false, failed:false, summary,
  enabled:computed(()=>summary.value?.enabled===true),
  capabilities:computed(()=>summary.value?.capabilities??[]),
  read:computed(()=>has('read')),
  handle:computed(()=>has('handle')&&has('read')),
  admin:computed(()=>has('admin')),
  badge:computed(()=>{
    const data=summary.value
    if(!data?.enabled || !has('read'))return ''
    const n=data.preferences.urgent_only?data.counts.urgent:data.counts.pending
    return n>99?'99+':n>0?String(n):''
  }),
  changed:0,
  reload,
})
let task:Promise<void>|undefined
let controller:AbortController|undefined
let timer=0
let errors=0
let active=false
function schedule() {
  clearTimeout(timer)
  if(!active||document.hidden||!session.value)return
  timer=window.setTimeout(()=>void refresh(),60_000*2**Math.min(errors,3)+Math.random()*3000)
}
function refresh():Promise<void> {
  if(task)return task
  if(!active||!session.value||document.hidden)return Promise.resolve()
  clearTimeout(timer)
  const auth=session.value
  const current=controller=new AbortController()
  const timeout=window.setTimeout(()=>current.abort(),12_000)
  task=api<Summary>(endpoint+'summary',{signal:current.signal}).then(value=>{
    if(!active||auth!==session.value||current!==controller)return
    if(value.enabled&&(!Array.isArray(value.capabilities)||!value.counts||!value.preferences))throw new Error()
    summary.value=value.enabled?value:undefined
    center.failed=false
    errors=0
  }).catch(e=>{
    if(!active||auth!==session.value||current!==controller)return
    errors++
    center.failed=!(e instanceof ApiError && [403,404].includes(e.status))
    // Never continue to expose the previous scope after losing authorization.
    summary.value=undefined
  }).finally(()=>{
    clearTimeout(timeout)
    if(current!==controller)return
    task=undefined
    center.ready=true
    schedule()
  })
  return task
}
async function reload(){
  // An in-flight poll may already have read a version older than this write.
  if(task)await task
  await refresh()
}
function visible(){
  clearTimeout(timer)
  if(!document.hidden)void refresh()
}
export function startAlerts(){
  if(active)return
  active=true
  document.addEventListener('visibilitychange',visible)
  void refresh()
}
export function stopAlerts(){
  active=false
  document.removeEventListener('visibilitychange',visible)
  clearTimeout(timer)
  controller?.abort()
  controller=undefined
  task=undefined
  center.ready=false
  center.failed=false
  summary.value=undefined
}
export function useAlerts(){return center}
