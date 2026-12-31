import { computed, onBeforeUnmount, reactive, ref, shallowRef, watch } from 'vue'
import { api, ApiError } from '../api'
import { endpoint, eligible, grouped, type AlertPage, type Incident, type Queue } from './model'
import { operation, notice } from './actions'
import { useAlerts } from './store'

type Filters = {
  queue:Queue;severity:string;category:string;parent:string;q:string;watched:boolean
  sort:'priority'|'severity';rising:boolean
}
function initial(queue:Queue): Filters {
  return {queue,severity:'',category:'',parent:'',q:'',watched:false,sort:'priority',rising:false}
}
const saved=new Map<number,{filters:Filters;page:number;size:number;offset:number}>()
export function useQueue(){
  const alerts=useAlerts()
  const historyId=Number(history.state?.ops||0)
  const previous=saved.get(historyId)
  let offset=previous?.offset??0
  function rememberOffset(){offset=window.scrollY}
  window.addEventListener('scroll',rememberOffset,{passive:true})
  const filters=reactive(previous?.filters??initial(alerts.summary?.preferences.queue??'pending'))
  const q=ref(filters.q)
  const size=ref(previous?.size??20)
  const page=ref(previous?.page??1)
  const refresh=ref(0)
  const data=shallowRef<AlertPage>()
  const issue=ref('')
  const busy=ref(false)
  const checked=ref(new Set<string>())
  const expanded=shallowRef<Record<string,Incident[]>>({})
  const loads=reactive(new Map<string,AbortController>())
  const locked=computed(()=>busy.value||operation.pending||!!issue.value||filters.q!==q.value.trim())
  const favorites=computed(()=>!!alerts.summary?.preferences.parents.length)
  const hasFilter=computed(()=>!!(filters.category||filters.severity||filters.parent||q.value||filters.watched||filters.rising))
  const criteria=computed(()=>{
    const args=new URLSearchParams({queue:filters.queue})
    if(filters.severity)args.set('severity',filters.severity)
    if(filters.category)args.set('category',filters.category)
    if(filters.parent)args.set('parent_asin',filters.parent)
    if(filters.q)args.set('q',filters.q)
    if(filters.watched)args.set('watched','1')
    if(filters.queue==='pending'){
      args.set('sort',filters.sort)
      if(filters.rising)args.set('rising_only','1')
    }
    return args.toString()
  })
  const rows=computed(()=>data.value?.items.flatMap(item=>[
    {item,member:false},
    ...(expanded.value[item.public_id]??[]).map(value=>({item:value,member:true})),
  ])??[])
  const selectable=computed(()=>alerts.handle?rows.value.map(r=>r.item).filter(eligible):[])
  const selected=computed(()=>selectable.value.filter(r=>checked.value.has(r.public_id)))
  function pick(queue:Queue,severity=''){
    filters.rising=false
    filters.queue=queue
    filters.severity=severity
    if(queue==='growth'&&filters.category!=='term')filters.category=''
  }
  function reset(){
    q.value=''
    Object.assign(filters,initial(filters.queue))
  }
  function choose(n:number,limit:number){page.value=n;size.value=limit}
  function select(id:string){
    if(locked.value)return
    if(checked.value.has(id))checked.value.delete(id)
    else if(checked.value.size>=50)notice('一次最多选择 50 条。')
    else if(selectable.value.some(r=>r.public_id===id))checked.value.add(id)
  }
  function all(){
    if(locked.value)return
    const values=selectable.value
    if(!values.length||checked.value.size===Math.min(50,values.length)){checked.value.clear();return}
    checked.value=new Set(values.slice(0,50).map(r=>r.public_id))
    if(values.length>50)notice('已选择当前页前 50 条。')
  }
  function members(row:Incident){
    const args=new URLSearchParams(criteria.value)
    if(grouped(row))args.set('group_key',row.group_key!)
    return grouped(row)?args.toString():''
  }
  async function preview(row:Incident){
    const key=row.public_id
    if(locked.value||!grouped(row))return
    if(loads.has(key)){
      loads.get(key)?.abort()
      loads.delete(key)
      return
    }
    const existing=expanded.value[key]
    if(existing){
      existing.forEach(v=>checked.value.delete(v.public_id))
      const next={...expanded.value}
      delete next[key]
      expanded.value=next
      return
    }
    const task=new AbortController()
    loads.set(key,task)
    try{
      const result=await api<AlertPage>(endpoint+'incidents?'+members(row)+'&page=1&page_size=5',{signal:task.signal})
      if(task.signal.aborted)return
      if(result.total!==row.member_count||!result.items.length){
        notice('活动状态已变化，正在重新读取。')
        refresh.value++
        return
      }
      expanded.value={...expanded.value,[key]:result.items.slice(0,5)}
    }catch{if(!task.signal.aborted)notice('暂时无法读取，点击活动数量可重试。')}
    finally{if(loads.get(key)===task)loads.delete(key)}
  }
  function cancelGroups(){
    loads.forEach(c=>c.abort())
    loads.clear()
    expanded.value={}
  }
  watch(q,(value,_,cleanup)=>{
    const timer=window.setTimeout(()=>{filters.q=value.trim()},240)
    cleanup(()=>window.clearTimeout(timer))
  })
  watch(()=>filters.category,value=>{
    if(value&&value!=='budget')filters.rising=false
  },{flush:'sync'})
  watch(criteria,()=>{page.value=1},{flush:'sync'})
  watch(()=>alerts.handle,()=>checked.value.clear())
  watch(()=>alerts.summary?.preferences.revision,()=>{
    if(filters.watched){
      if(!favorites.value)filters.watched=false
      else refresh.value++
    }
  })
  let restore=previous?.offset
  watch([criteria,page,size,refresh,()=>alerts.changed],async([query,n,limit],_,cleanup)=>{
    const task=new AbortController()
    cleanup(()=>task.abort())
    busy.value=true
    issue.value=''
    checked.value.clear()
    cancelGroups()
    try{
      const url=endpoint+'incidents?'+query+'&page='+n+'&page_size='+limit
      const response=await api<AlertPage>(url,{signal:task.signal})
      if(task.signal.aborted)return
      if(n>1&&!response.items.length){page.value=Math.max(1,Math.ceil(response.total/limit));return}
      data.value=response
      if(restore){
        const top=restore
        requestAnimationFrame(()=>{if(!task.signal.aborted)window.scrollTo({top,behavior:'instant'})})
        restore=undefined
      }
    }catch(e){
      if(task.signal.aborted)return
      data.value=undefined
      issue.value=e instanceof ApiError&&e.status===403?'负责产品范围已变化，请重新读取。':'暂时无法读取预警，请稍后重试。'
      if(e instanceof ApiError&&e.status===403)void alerts.reload()
    }finally{if(!task.signal.aborted)busy.value=false}
  },{immediate:true})
  onBeforeUnmount(()=>{
    window.removeEventListener('scroll',rememberOffset)
    cancelGroups()
    if(!alerts.read){saved.clear();return}
    saved.set(historyId,{filters:{...filters,q:q.value.trim()},page:page.value,size:size.value,offset})
    if(saved.size>60)saved.delete(saved.keys().next().value!)
  })
  return {filters,q,page,size,data,refresh,issue,busy,checked,expanded,loads,locked,favorites,hasFilter,rows,selectable,
    selected,pick,reset,choose,select,all,members,preview}
}
