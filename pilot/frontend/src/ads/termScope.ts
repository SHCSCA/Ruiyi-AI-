import { computed } from 'vue'
import { useOps, type Entity } from '../ops/context'
import { entityAdName } from '../ops/adLabels'
import { adName, productParams, setProduct, type GroupRef } from './model'
import { endpoint, useRead } from './query'

type TopGroup = {release_id:number; group: GroupRef | null}

export function useTermScope() {
  const ops=useOps()
  const product=computed(()=>ops.selection.child_asin || ops.selection.parent_asin)
  const productQuery=computed(()=>productParams(ops.selection))
  const keyword=computed(()=>ops.selection.keyword?.trim() || '')
  const explicit=computed<GroupRef|undefined>(()=>{
    const {campaign_id,group_id,campaign_name,group_name}=ops.selection
    return campaign_id && group_id ? {campaign_id,group_id,campaign_name,group_name}:undefined
  })
  // Keep an automatic suggestion local. Re-evaluate it on every range change;
  // a group explicitly chosen by an operator remains pinned.
  const source=computed(()=>explicit.value?'':endpoint('top-group',{
    ...ops.range,...productQuery.value,campaign_id:ops.selection.campaign_id,term:keyword.value,
  }))
  const top=useRead<TopGroup>(source,0)
  const waiting=computed(()=>!!source.value && !top.current.value && !top.issue.value)
  const chosen=computed(()=>explicit.value || (top.current.value ? top.data.value?.group:undefined))
  const visible=computed(()=>{
    const row=explicit.value || (source.value ? top.data.value?.group:undefined)
    return ops.selection.campaign_id && row?.campaign_id!==ops.selection.campaign_id ? undefined : row
  })
  const campaign=computed(()=>ops.selection.campaign_id || visible.value?.campaign_id)
  const campaignLabel=computed(()=>campaign.value
    ? adName(visible.value?.campaign_name,campaign.value,'广告活动',ops.selection.campaign_name) : '')
  const groupLabel=computed(()=>visible.value ? adName(visible.value.group_name,visible.value.group_id,'广告组') : '')
  const scope=computed(()=>({...productQuery.value,campaign_id:campaign.value}))
  function selectProduct(item:Entity|null) {
    ops.selection=setProduct(item)
  }
  function selectCampaign(item:Entity|null) {
    ops.selection={...productQuery.value,campaign_id:item?.id,campaign_name:item?entityAdName(item,'campaign'):undefined}
  }
  function selectGroup(item:Entity|null) {
    ops.selection={...scope.value,campaign_name:campaignLabel.value,group_id:item?.id,group_name:item?entityAdName(item,'group'):undefined}
  }
  function releaseKeyword(pin=false) {
    if (!keyword.value) return
    const selected=chosen.value
    ops.selection=pin&&selected ? {...productQuery.value,campaign_id:selected.campaign_id,
      campaign_name:selected.campaign_name||undefined,group_id:selected.group_id,
      group_name:selected.group_name||undefined} : {...productQuery.value}
  }
  return {product,productQuery,keyword,waiting,chosen,campaign,campaignLabel,groupLabel,scope,explicit,
    selectProduct,selectCampaign,selectGroup,releaseKeyword,top}
}
