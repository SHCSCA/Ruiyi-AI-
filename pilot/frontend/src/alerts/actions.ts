import { reactive } from 'vue'
import { api, ApiError } from '../api'
import { eligible,endpoint,type Action,type Incident } from './model'
import { useAlerts } from './store'

export const operation=reactive({pending:false,text:'',undo:''})
let timer=0
export function notice(text='',undo=''){
  clearTimeout(timer)
  Object.assign(operation,{text,undo})
  if(text)timer=window.setTimeout(()=>notice(),undo?8000:5000)
}
async function post(route:string,body:Record<string,unknown>,text:string) {
  const alerts=useAlerts()
  if(operation.pending||!alerts.handle)return
  operation.pending=true
  notice()
  try{
    const id=crypto.randomUUID()
    const response=await api<{request_id:string;count:number}>(endpoint+route,{
      method:'POST',body:JSON.stringify({...body,request_id:id}),
    })
    if(response.request_id!==id || !response.count)throw new Error()
    alerts.changed++
    notice((response.count>1?response.count+' 条 · ':'')+text,route==='actions'?id:'')
  }catch(e){
    if(e instanceof ApiError&&e.status===403){
      notice('权限范围已变更，请核对后再操作。')
    }else if(e instanceof ApiError&&e.status===409){
      notice('状态已变化，已为您重新读取。')
    }else{
      notice('暂时无法确认处理结果，请核对记录，避免重复操作。')
    }
    alerts.changed++
  }finally{
    operation.pending=false
    void alerts.reload()
  }
}
export function act(action:Action,rows:Incident[]){
  if(!rows.length||rows.length>50||new Set(rows.map(r=>r.public_id)).size!==rows.length)return
  if(action==='resolved'&&rows.length!==1)return
  if(rows.some(r=>r.status===action||(!eligible(r)&&!(action==='resolved'&&r.status==='snoozed'&&r.severity!=='OPP'))))return
  const items=rows.map(({public_id,revision})=>({public_id,revision}))
  return post('actions',{action,items},{
    resolved:'已标记为已处理',followup:'已设为明天复查',snoozed:'已设为 7 天内不再提醒',
  }[action])
}
export function undo(){
  if(operation.undo)return post('undo',{original_id:operation.undo},'已撤销操作')
}
