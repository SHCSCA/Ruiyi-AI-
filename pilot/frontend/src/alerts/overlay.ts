import { reactive } from 'vue'
import { can } from '../api'
import { selectAlert, shift, useOps, type Selection, type View, validRange } from '../ops/context'
import { useAlerts } from './store'
import type { Detail } from './model'

export const incidentOverlay=reactive({id:'',members:'',preferences:false})
export function openPreferences(){
  if(!useAlerts().read || incidentOverlay.id || document.getElementById('app')?.inert)return
  incidentOverlay.preferences=true
}
export function showIncident(id:string,members=''){
  if(!useAlerts().read||!/^[a-f0-9]{32}$/.test(id))return
  const ops=useOps()
  if(!ops.ready){
    location.assign('/workbench-next#alerts/'+id)
    return
  }
  if(document.getElementById('app')?.inert&&!incidentOverlay.id)return
  incidentOverlay.id=id
  incidentOverlay.members=members
  selectAlert(id)
}
export function dismissIncident(){
  incidentOverlay.id=''
  incidentOverlay.members=''
  selectAlert()
}
export function openCenter(){
  if(!useAlerts().read)return
  const ops=useOps()
  if(ops.ready)ops.navigate('alerts')
  else location.assign('/workbench-next#alerts')
}
export function sceneTarget(item:Detail,chosenGroup='') {
  const scene=item.scene
  const end=scene.end_date||item.day
  const start=scene.start_date||end
  if(!validRange(start,end))return
  const next:Selection={fromIncident:item.public_id,sceneRange:[start,end],
    parent_asin:scene.parent_asin||undefined}
  let view:View
  if(item.category==='rank'){
    if(!can('matrix:read')||!scene.child_asin||!scene.keyword)return
    view='matrix'
    next.initialTerm=scene.keyword
    next.child_asin=scene.child_asin
  }else if(item.category==='term'){
    if(!can('terms:read')||!scene.campaign_id||!scene.group_id||!scene.term)return
    view='terms'
    next.campaign_id=scene.campaign_id
    next.group_id=scene.group_id
    next.termFocus=scene.term
  }else{
    if(!can('ads:read')||!scene.campaign_id)return
    view='ads'
    next.campaign_id=scene.campaign_id
    next.ad_type=scene.ad_type||'SP'
    if(item.budget_evidence&&next.ad_type==='SP'){
      if(item.budget_evidence.changes_restricted!==false)return
      const first=useOps().context.first_day
      const since=shift(end,-6)
      next.sceneRange=[since<first?first:since,end]
      next.campaign_name=item.object
      next.budgetTimeline=true
    }else if(next.ad_type==='SP'){
      next.group_id=scene.group_id||chosenGroup||(item.groups.length===1?item.groups[0].id:undefined)
      next.group_name=item.groups.find(g=>g.id===next.group_id)?.name
    }
    next.focus='timeline'
    if(start===end&&!next.budgetTimeline)next.day=end
  }
  return {view,selection:next}
}
