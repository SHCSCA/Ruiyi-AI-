<script setup lang="ts">
import { computed, ref } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import { attribution, number, pct, usd, original, type Placement } from './model'
import SegmentedControl from '../components/SegmentedControl.vue'
import InfoTip from '../components/InfoTip.vue'
import { endpoint, useRead } from './query'

const props=defineProps<{path:string;query:Record<string,string|number|undefined>;window:number}>()
const days=ref(props.window)
const region=ref('all')
const positions=[
  {value:'all',label:'全部广告位'}, {value:'top',label:'搜索结果顶部'}, {value:'rest',label:'其他站内位置'},
  {value:'product',label:'商品详情页'}, {value:'other',label:'其他位置'},
]
const source=computed(()=>endpoint(props.path,{...props.query,window:days.value,placement:region.value}))
const {data,busy,issue,denied,load}=useRead<{
  release_id:number;items:Placement[];summary:Placement;note?:string|null;modifier_day?:string|null
}>(source)
const rows=computed(()=>data.value?[...data.value.items,{...data.value.summary,placement:'合计'}]:[])
function modifier(v:Placement['bid_modifier_pct']) {
  return original(v) ? (Number(v)>0?'+':'')+pct(v) : '—'
}
</script>
<template>
  <div class="stack panel">
    <div class="panel-head">
      <div><h3>广告位表现与加价 <InfoTip text="这里显示整个活动的表现，各广告位的花费占比按本活动全部广告位的总花费计算。"/></h3></div>
      <div class="toolbar">
        <span class="muted">订单归因</span>
        <SegmentedControl label="订单归因" :model-value="days" :options="attribution"
            @update:model-value="days=Number($event)"/>
      </div>
    </div>
    <div class="toolbar">
      <SegmentedControl label="选择广告位" :model-value="region" :options="positions" @update:model-value="region=String($event)"/>
    </div>
    <span class="muted" v-if="data?.modifier_day">加价比例取自 {{data.modifier_day}} 的活动设置。</span>
    <p v-if="data?.note" class="notice" :class="{warning:days===1}">{{data.note}}</p>
    <StateFeedback v-if="busy&&!data" state="loading" />
    <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load" />
    <StateFeedback v-else-if="!data?.items.length" state="empty" message="当前区间暂无所选广告位表现。">
      <button v-if="region!=='all'" @click="region='all'">查看全部广告位</button>
    </StateFeedback>
    <div class="table-wrap" :class="{'is-refreshing':busy}" :aria-busy="busy" v-else>
      <table aria-label="广告位表现与加价">
        <thead>
          <tr><th>广告位</th><th>加价比例</th><th>曝光</th><th>点击 / CTR</th><th>花费 / 占比</th>
            <th>CPC</th><th>订单 / CVR</th><th>销售额</th><th>ACOS</th><th>ROAS</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(item,i) in rows" :key="i">
            <td>{{item.placement}}</td><td>{{modifier(item.bid_modifier_pct)}}</td>
            <td>{{number(item.impressions)}}</td><td>{{number(item.clicks)}}<small>{{pct(item.ctr)}}</small></td>
            <td><b>{{usd(item.spend)}}</b><small>{{pct(item.spend_share)}}</small></td>
            <td>{{usd(item.cpc)}}</td><td>{{number(item.orders)}}<small>{{pct(item.cvr)}}</small></td>
            <td>{{usd(item.sales)}}</td><td>{{pct(item.acos)}}</td><td>{{number(item.roas,2)}}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
<style scoped>
button[aria-pressed=true]{border-color:var(--aqua);background:var(--tint);color:var(--accent)}
th,td{font-size:12px;text-align:right;padding:9px}
th:first-child,td:first-child{text-align:left}
small{display:block;color:var(--muted)}
b{color:var(--info)}
tbody tr:last-child td{font-weight:650;background:var(--subtle)}
</style>
