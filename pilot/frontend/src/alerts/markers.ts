import { computed,shallowRef,watch } from 'vue'
import { api,ApiError } from '../api'
import { useOps } from '../ops/context'
import { useAlerts } from './store'
import { endpoint,type Incident,type Scene } from './model'

type PageKind='overview'|'ads'|'matrix'|'terms'
interface Reply {items:Incident[]; markers:(Incident|null)[]}
const key=(s:Scene)=>JSON.stringify([s.ad_type,s.campaign_id,s.group_id,s.term,s.parent_asin,s.child_asin])

/** Keep optional indicators out of the published report, its cache and CSV contract. */
export function usePageAlerts(view:PageKind, visible:()=>Scene[], available:()=>boolean){
  const alerts=useAlerts()
  const ops=useOps()
  const matches=shallowRef(new Map<string,Incident>())
  const top=shallowRef<Incident[]>([])
  const request=computed(()=>{
    if(!alerts.read||!available())return
    const keys=visible()
    if(!keys.length&&view!=='overview')return
    return {keys,range:{...ops.range}}
  })
  watch([request,()=>alerts.summary?.revision,()=>alerts.changed],([input],_,cleanup)=>{
    if(!input){
      matches.value=new Map()
      top.value=[]
      return
    }
    const task=new AbortController()
    const timer=window.setTimeout(async()=>{
      try{
        const next=new Map<string,Incident>()
        const batch=input.keys
        for(let i=0;i<Math.max(1,batch.length);i+=50){
          const keys=batch.slice(i,i+50)
          const result=await api<Reply>(endpoint+'markers',{
            method:'POST',signal:task.signal,body:JSON.stringify({view,...input.range,keys}),
          })
          if(task.signal.aborted)return
          if(view==='overview')top.value=result.items.filter(r=>r.severity==='P0'&&r.status==='pending').slice(0,3)
          keys.forEach((scene,n)=>{
            const item=result.markers[n]
            if(item)next.set(key(scene),item)
          })
        }
        matches.value=next
      }catch(e){
        if(task.signal.aborted)return
        matches.value=new Map()
        top.value=[]
        if(e instanceof ApiError&&e.status===403)void alerts.reload()
      }
    },130)
    cleanup(()=>{clearTimeout(timer);task.abort()})
  },{immediate:true})
  return {top, marker:(scene:Scene)=>matches.value.get(key(scene))}
}
