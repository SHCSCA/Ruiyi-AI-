import { onScopeDispose, ref, shallowRef, watch } from 'vue'
import { api, ApiError } from '../api'

export const base = '/api/v2/admin/rbac'
export type Mode = 'ALL_PILOT' | 'CATEGORY' | 'CUSTOM_ASIN'
export type Page<T> = { items:T[]; page:number; page_size:number; total:number }
export type ParentItem = { parent_asin:string; title:string|null; category:string|null; child_count:number }
export type Catalog = Page<ParentItem> & { categories:{code:string;label:string;count:number}[] }
export type Audience = { parents:string[]; parent_count:number }
export type Scope = { scope_mode:Mode; scope_keys:string[] }
export type User = Audience & Scope & {
  id:string; username:string; display_name:string; role:string; active:boolean
  auth_version:number; last_login:string|null
}
export type Users = Page<User> & { admin_count:number }
export type Permission = { code:string; label:string; admin_only:boolean }
export type Role = {
  id:string; code:string; name:string; builtin:boolean; is_admin:boolean
  permissions:string[]; revision:number; user_count:number
}
export type Roles = { items:Role[]; permissions:Permission[] }
export type Entry = {
  id:number; actor:string; action:string; target:string|null; permission:string|null
  outcome:number; reason:string|null; request_id:string|null; created_at:string
  before:Record<string,unknown>|null; after:Record<string,unknown>|null
}

export const scopes:Record<Mode,string> = {
  ALL_PILOT:'全部授权产品', CATEGORY:'按品类分配', CUSTOM_ASIN:'按具体产品分配',
}
export const categoryNames:Record<string,string> = {
  shower:'淋浴',faucet:'龙头',tub:'浴缸',unclassified:'未分类',
}
export const category = (code:string|null) => categoryNames[code || 'unclassified'] || code || '未分类'
export const roleName = (roles:Role[],code:string) => roles.find(r=>r.code===code)?.name || code
export function scopeName(mode:Mode,keys:string[]) {
  if(mode==='CATEGORY') return keys.map(category).join('、') || '尚未选择品类'
  return scopes[mode]
}

const localClock=new Intl.DateTimeFormat('sv-SE',{
  timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',
})
export function bj(value:string|null) {
  if(!value || !Number.isFinite(Date.parse(value)))return '—'
  return localClock.format(new Date(value))
}

export function path(name:string,fields:Record<string,number|string|undefined>={}) {
  const q=new URLSearchParams()
  for(const [key,value] of Object.entries(fields)){
    if(value!==undefined&&value!=='')q.set(key,String(value))
  }
  return base+name+(q.size?'?'+q:'')
}

export function read<T>(url:()=>string,delay=0) {
  const data=shallowRef<T>()
  const loading=ref(false)
  const problem=ref('')
  const denied=ref(false)
  let controller:AbortController|undefined
  let timer:number|undefined
  function cancel(){
    window.clearTimeout(timer)
    controller?.abort()
    controller=undefined
  }
  function load(debounce=false) {
    cancel()
    data.value=undefined
    problem.value=''
    denied.value=false
    const endpoint=url()
    loading.value=!!endpoint
    if(!endpoint)return
    const task=controller=new AbortController()
    async function run() {
      try{
        const result=await api<T>(endpoint,{signal:task.signal})
        if(!task.signal.aborted)data.value=result
      }catch(e){
        if(task.signal.aborted)return
        problem.value=e instanceof Error?e.message:'读取失败，请稍后重试。'
        denied.value=e instanceof ApiError&&e.status===403
      }finally{
        if(!task.signal.aborted)loading.value=false
      }
    }
    if(debounce&&delay)timer=window.setTimeout(run,delay)
    else void run()
  }
  watch(url,(_,old)=>load(!!old),{immediate:true,flush:'sync'})
  onScopeDispose(cancel)
  return {data,loading,problem,denied,reload:()=>load()}
}

export function mutate<T>(route:string,method:'POST'|'PUT'|'DELETE',body?:unknown,signal?:AbortSignal) {
  return api<T>(base+route,{method,body:body===undefined?undefined:JSON.stringify(body),signal})
}

export function mutation() {
  const busy=ref(false)
  const issue=ref('')
  const locked=ref(false)
  const lifetime=new AbortController()
  onScopeDispose(()=>lifetime.abort())
  async function save<T>(action:(signal:AbortSignal)=>Promise<T>,onSuccess:(value:T)=>void) {
    if(busy.value||locked.value)return
    issue.value=''
    busy.value=true
    try {
      const value=await action(lifetime.signal)
      if(!lifetime.signal.aborted)onSuccess(value)
    }catch(error) {
      if(lifetime.signal.aborted)return
      issue.value=error instanceof Error?error.message:'保存未完成。'
      locked.value=!(error instanceof ApiError)||[0,403,404,409].includes(error.status)||error.status>=500
    }finally{busy.value=false}
  }
  return {busy,issue,locked,save}
}
