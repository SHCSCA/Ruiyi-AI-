<script setup lang="ts">
import { computed, ref } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import { number, pct, usd, original, type Placement } from './model'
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
  return original(v) ? (Number(v)>0?'+':'')+pct(v) : '--'
}
</script>
<template>
  <div class="stack panel">
    <div class="panel-head">
      <div><h3>广告位表现与加价</h3><p>活动层级 · 花费占比以本活动全部广告位花费为基准。</p></div>
      <div class="toolbar">
        <span class="muted">订单归因</span>
        <button class="btn sm" v-for="n in [1,7,14,30]" :key="n" :aria-pressed="days===n" @click="days=n">{{n}} 天</button>
      </div>
    </div>
    <div class="toolbar">
      <button class="btn sm" v-for="pos in positions" :key="pos.value" :aria-pressed="pos.value===region"
              @click="region=pos.value">{{pos.label}}</button>
    </div>
    <span class="muted" v-if="data?.modifier_day">加价比例取自 {{data.modifier_day}} 的活动设置。</span>
    <p v-if="data?.note" class="notice" :class="{warning:days===1}">{{data.note}}</p>
    <StateFeedback v-if="busy" state="loading" />
    <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load" />
    <StateFeedback v-else-if="!data?.items.length" state="empty" message="当前区间暂无所选广告位表现。">
      <button v-if="region!=='all'" @click="region='all'">查看全部广告位</button>
    </StateFeedback>
    <div class="table-wrap" v-else>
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
