import { onMounted, onScopeDispose, ref } from 'vue'
import { api, ApiError, can, session } from '../api'
import { toast } from '../motion'
import { publicationHeld, useOps } from './context'

interface RefreshReply {
  status:'updated'|'running'|'cooldown'|'unavailable'
  published_at:string
  release_id:number
  retry_after_seconds?:number
  message?:string
}

export const refreshingToday=ref(false)
const minute=60_000
let holdUntil=0
let waitingText=''

function formatter(timeZone:string){
  return new Intl.DateTimeFormat('sv-SE',{timeZone,year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'})
}
const west=formatter('America/Los_Angeles')
const china=formatter('Asia/Shanghai')

export function publicationTitle(value:string){
  const stamp=Date.parse(value)
  if(!Number.isFinite(stamp))return '更新时间待核实'
  return '美西更新时刻 '+west.format(stamp)+' · 北京更新时刻 '+china.format(stamp)+' · 每 15 分钟自动同步'
}

export function ageLabel(value:string,now:number){
  const elapsed=Math.max(0,now-Date.parse(value))
  const minutes=Math.floor(elapsed/minute)
  const text=!Number.isFinite(minutes)?'更新时间待核实'
    :minutes<1?'刚刚更新'
    :minutes<60?'更新于 '+minutes+' 分钟前'
    :'更新于 '+Math.floor(minutes/60)+' 小时前'
  return {text,next:Number.isFinite(elapsed)?minute-elapsed%minute+10:minute}
}

function cooldown(){
  const minutes=Math.max(1,Math.ceil((holdUntil-performance.now())/minute))
  return '数据刚更新过，请约 '+minutes+' 分钟后再试'
}

// A single operation is shared by the header and the accessible action in the campaign drawer.
// Only an explicit click may initiate a collection. Neither polling nor errors replay a POST.
export async function refreshToday(){
  const ops=useOps()
  const actor=session.value
  if(!actor || !ops.ready || !can('overview:read') || refreshingToday.value)return
  if(performance.now()<holdUntil){
    toast(waitingText||cooldown())
    return
  }
  refreshingToday.value=true
  let published=false
  try{
    const reply=await api<RefreshReply>('/api/v2/operations/refresh-today',{method:'POST'})
    if(actor!==session.value)return
    const {status,release_id:release,retry_after_seconds:seconds}=reply
    published=status==='updated'
    const successful=published||status==='cooldown'
    const wait=typeof seconds==='number' && Number.isFinite(seconds) && seconds>0 ? seconds : successful?180:0
    holdUntil=performance.now()+wait*1000
    waitingText=successful?'':status==='running'?'今日数据正在同步，完成后会自动更新'
      :reply.message||'暂时无法同步，请稍后再试'
    if(published || release>ops.context.release_id){
      if(!Number.isSafeInteger(release)||release<=0||!Number.isFinite(Date.parse(reply.published_at))){
        throw new Error('无法核实发布时间')
      }
      await ops.refresh(release)
    }
    if(actor!==session.value)return
    if(published)toast(publicationHeld()?'今日盘中已更新，当前操作结束后显示新数据':'今日盘中已更新')
    else toast(status==='cooldown'?cooldown():waitingText)
  }catch(error){
    if(actor===session.value){
      toast(published?'今日数据已发布，页面暂未更新，请稍后查看'
        :error instanceof ApiError&&error.status===403?'当前账号无权刷新今日数据'
        :'暂时无法确认同步结果，已保留原有数据')
    }
  }finally{refreshingToday.value=false}
}

/** Passive GETs only, while this signed-in operations workspace is visible. */
export function usePublicationPolling(){
  const ops=useOps()
  let timer:number|undefined
  let disposed=false
  function schedule(){
    clearTimeout(timer)
    if(!disposed&&!document.hidden)timer=window.setTimeout(poll,minute)
  }
  async function poll(){
    if(disposed || document.hidden)return
    if(ops.ready && !refreshingToday.value && !publicationHeld()){
      try{await ops.refresh()}
      catch{/* Keep the last verified snapshot until the next visible interval. */}
    }
    schedule()
  }
  function visibility(){
    clearTimeout(timer)
    if(!document.hidden)void poll()
  }
  onMounted(()=>{
    document.addEventListener('visibilitychange',visibility)
    schedule()
  })
  onScopeDispose(()=>{
    disposed=true
    clearTimeout(timer)
    document.removeEventListener('visibilitychange',visibility)
  })
}
