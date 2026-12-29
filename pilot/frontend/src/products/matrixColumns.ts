import { computed, ref } from 'vue'
import { session } from '../api'
import { useOps } from '../ops/context'
import { labels, type Field } from './metrics'

export interface Column {
  id:string
  title:string
  fields: Field[]
}
export const full: Column[] = [
  {id:'sales',title:'销售额',fields:['sales']},
  {id:'units',title:'销量 / 订单',fields:['units','orders']},
  {id:'sessions',title:'会话数',fields:['sessions']},
  {id:'views',title:'页面浏览量',fields:['page_views']},
  {id:'conversion',title:'订单 / 销量转化',fields:['cvr','volume_cvr']},
  {id:'exposure',title:'曝光',fields:['impressions']},
  {id:'clicks',title:'点击 / CTR',fields:['clicks','ctr']},
  {id:'cpc',title:'CPC',fields:['cpc']},
  {id:'spend',title:'广告花费',fields:['spend']},
  {id:'ad_sales',title:'广告销售额',fields:['ad_sales']},
  {id:'ad_orders',title:'广告单 / 件 / 转化',fields:['ad_orders','ad_units','ad_cvr']},
  {id:'acos',title:'ACOS / 目标',fields:['acos']},
  {id:'tacos',title:'TACOS',fields:['tacos']},
  {id:'roas',title:'ROAS',fields:['roas']},
  {id:'organic',title:'自然单 / 占比',fields:['natural_orders','natural_share']},
  {id:'stock',title:'FBA 可售 / 天数',fields:['stock','dos']},
]
const compact: Column[] = [
  {id:'sales',title:'销售 / 单 / 件',fields:['sales','orders','units']},
  {id:'traffic',title:'会话 / 浏览',fields:['sessions','page_views']},
  {id:'conversion',title:'转化 / 自然',fields:['cvr','volume_cvr','natural_share','natural_orders']},
  {id:'clicks',title:'曝光 / 点击',fields:['impressions','clicks','ctr']},
  {id:'spend',title:'花费 / CPC',fields:['spend','cpc']},
  {id:'ad_sales',title:'广告销售',fields:['ad_sales','ad_orders','ad_units','ad_cvr']},
  {id:'acos',title:'ACOS / 目标',fields:['acos']},
  {id:'tacos',title:'TACOS / 回报',fields:['tacos','roas']},
  {id:'stock',title:'可售 / 天数',fields:['stock','dos']},
]
// Keep the catalog entry so the existing account's other preferences survive the upgrade.
export const ids = full.filter(col=>col.id!=='stock').map(col=>col.id)
export function useColumns() {
  const ops = useOps()
  const key = ['ruiyi','matrix','v1',session.value?.user.username,ops.context.store_id].join('.')
  const dense = ref(true)
  const picked = ref([...ids])
  const warning = ref(false)
  try {
    const stored = JSON.parse(localStorage.getItem(key) ?? 'null') as unknown
    if (Array.isArray(stored)) {
      const fields = ids.filter(k=>stored.includes(k))
      if (fields.length) picked.value = fields
    }
  } catch { warning.value = true }
  function save(keys:string[]) {
    const updated = ids.filter(k=>keys.includes(k))
    if (!updated.length) return
    picked.value = updated
    try {
      localStorage.setItem(key,JSON.stringify(updated))
      warning.value = false
    } catch { warning.value = true }
  }
  const columns = computed(() => {
    const groups = full.filter(c=>picked.value.includes(c.id))
    if (!dense.value) return groups
    const visible = new Set(groups.flatMap(c=>c.fields))
    return compact.flatMap(c => {
      const fields=c.fields.filter(k=>visible.has(k))
      if (!fields.length) return []
      return [{ ...c, fields, title: fields.length===c.fields.length ? c.title : fields.map(k=>labels[k]).join(' / ') }]
    })
  })
  return { dense,picked,columns,warning,save }
}
