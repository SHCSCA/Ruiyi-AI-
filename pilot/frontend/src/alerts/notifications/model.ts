import { computed, onMounted, onScopeDispose, ref, shallowRef } from 'vue'
import { api, ApiError } from '../../api'
import { toast } from '../../motion'
import { mutation } from '../../rbac/model'

export const root='/api/v2/admin/alerts/notifications/'
export type Company='TEAM_DM'|'GROUP'
type Mode='SELF'|'OFF'|Company
export type Recipient={key:string; label:string; kind:Company; account:string}
export type Route=Recipient&{enabled:boolean; parents:string[]}
export type Routes={revision:number; items:Route[]; parents:{asin:string;name:string}[]}
type Options={
  daily_limit:number
  quiet_start:string
  quiet_end:string
  brief_time:string
  brief_enabled:boolean
  send_empty:boolean
  p0_enabled:boolean
  detail:'summary'|'minimal'
}
export type Channel=Options&{
  revision:number; mode:Mode; max_mode:Mode; ready:boolean
  used:number; self_label:string; can_test:boolean; test_wait:number; warning:string; targets:Recipient[]
}
export type Job={id:string;created_at:string;kind:string;target:string;status:string;reason:string;summary:string}
export type Detail=Job&{public_id:string|null;events:{at:string;status:string;reason:string;attempt:number}[]}
export type TestReceipt=Pick<Job,'id'|'status'>&{test_wait:number}
export type Confirm='start'|'stop'|'test'
export const modes:Record<Mode,string>={OFF:'关闭',SELF:'仅允许发给本人',TEAM_DM:'团队单聊',GROUP:'钉钉群聊'}

// Never use a server identifier or an exception as user-facing copy.
export function label(text:string|null|undefined,fallback='—'){
  return text&&!/outbox|lease|epoch|unknown|processQueryKey|source_digest|userId|webhook|accessToken|AppSecret|robotCode|corpId|TEAM_DM|\b(?:SELF|OFF|GROUP|P0|P1)\b/i.test(text)
    ? text : fallback
}
export function post<T>(suffix:string,revision:number,fields:object,signal:AbortSignal){
  return api<T>(root+suffix,{method:suffix==='test'?'POST':'PUT',signal,
    body:JSON.stringify({...fields,revision,request_id:crypto.randomUUID()})})
}
function draftOf(c:Channel):Options{
  const {daily_limit,quiet_start,quiet_end,brief_time,brief_enabled,send_empty,p0_enabled}=c
  return {daily_limit,quiet_start,quiet_end,brief_time,brief_enabled,send_empty,p0_enabled,
    detail:c.max_mode==='SELF'?c.detail:'minimal'}
}
export function useChannel(){
  const data=shallowRef<Channel>()
  const draft=ref<Options>()
  const loading=ref(true)
  const receipt=ref<TestReceipt>()
  const unavailable=ref(false)
  const denied=ref(false)
  const {busy,locked,issue,save}=mutation()
  const dirty=computed(()=>!!data.value&&!!draft.value&&JSON.stringify(draft.value)!==JSON.stringify(draftOf(data.value)))
  const active=computed(()=>!!data.value&&data.value.mode!=='OFF')
  const ready=computed(()=>!!data.value?.ready&&!unavailable.value)
  const running=computed(()=>active.value&&ready.value&&data.value?.mode===data.value?.max_mode)
  const wait=ref(0)
  let resume=0
  const clock=computed(()=>String(Math.floor(wait.value/60)).padStart(2,'0')+':'+String(wait.value%60).padStart(2,'0'))
  const canTest=computed(()=>running.value&&data.value?.mode==='SELF'&&data.value.can_test
    &&!wait.value&&!busy.value&&!locked.value&&!dirty.value)
  const canEdit=computed(()=>ready.value&&!locked.value&&!busy.value&&data.value?.max_mode!=='OFF'
    &&(!active.value||running.value))
  const canClose=computed(()=>active.value&&!locked.value&&!busy.value)
  const state=computed(()=>data.value?.warning?.includes('暂停')?'已暂停':
    !ready.value?'发送服务未就绪':active.value&&!running.value?'已暂停':
    modes[data.value?.mode??'OFF'])
  let task:AbortController|undefined
  function countdown(seconds:number){
    wait.value=Math.max(0,Math.ceil(seconds))
    resume=Date.now()+wait.value*1000
  }
  function reset(){
    if(data.value)draft.value=draftOf(data.value)
    if(!locked.value)issue.value=''
  }
  function accept(c:Channel,replace:boolean){
    unavailable.value=false
    denied.value=false
    countdown(c.test_wait)
    if(c.mode!=='SELF'||!c.test_wait)receipt.value=undefined
    if(!replace&&data.value&&dirty.value){
      if(data.value.revision!==c.revision||data.value.max_mode!==c.max_mode){
        issue.value='其他管理员已更新设置，请重新载入后核对。'
        locked.value=true
      }
      // Keep the original revision until the editor explicitly reloads.
      data.value={...c,revision:data.value.revision}
      return
    }
    data.value=c
    draft.value=draftOf(c)
    if(replace){locked.value=false;issue.value=''}
  }
  async function reload(explicit=true){
    if(busy.value||(!explicit&&(task||document.hidden)))return
    task?.abort()
    const request=task=new AbortController()
    loading.value=!data.value
    try{
      const c=await api<Channel>(root+'channel',{signal:request.signal})
      if(!request.signal.aborted)accept(c,explicit)
    }catch(e){
      if(request.signal.aborted)return
      unavailable.value=true
      if(e instanceof ApiError&&e.status===403){
        data.value=undefined
        draft.value=undefined
        receipt.value=undefined
        denied.value=true
      }
    }finally{
      if(request===task){task=undefined;loading.value=false}
    }
  }
  function stopRead(){
    task?.abort()
    task=undefined
  }
  async function change(mode:Mode){
    const c=data.value
    if(!c||!draft.value||!(mode==='OFF'?canClose.value:canEdit.value))return
    stopRead()
    const body=mode==='OFF'?{mode}:{...draft.value,mode}
    await save(signal=>post<Channel>('channel',c.revision,body,signal),value=>{
      accept(value,true)
      receipt.value=undefined
      toast(mode==='OFF'?'通知通道已关闭':c.mode==='OFF'?'通知通道已开启':'通知设置已保存')
    })
  }
  async function test(){
    const c=data.value
    if(!c||!canTest.value)return
    stopRead()
    await save(signal=>post<TestReceipt>('test',c.revision,{},signal),value=>{
      receipt.value=value
      countdown(value.test_wait)
      data.value={...c,can_test:false}
    })
    if(!locked.value)void reload(false)
  }
  function tick(){
    if(!wait.value)return
    wait.value=Math.max(0,Math.ceil((resume-Date.now())/1000))
    if(!wait.value)void reload(false)
  }
  function visible(){
    if(!document.hidden){tick();void reload(false)}
  }
  onMounted(()=>{
    document.addEventListener('visibilitychange',visible)
    void reload()
  })
  const ticker=window.setInterval(tick,1000)
  const pulse=window.setInterval(()=>void reload(false),30000)
  onScopeDispose(()=>{
    stopRead()
    document.removeEventListener('visibilitychange',visible)
    clearInterval(ticker)
    clearInterval(pulse)
  })
  return {data,draft,dirty,ready,active,running,state,canEdit,canClose,canTest,wait,clock,receipt,
    loading,unavailable,denied,busy,issue,locked,reset,reload,change,test}
}
