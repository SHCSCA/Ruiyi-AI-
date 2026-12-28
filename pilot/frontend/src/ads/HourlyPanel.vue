<script setup lang="ts">
import { computed, ref } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import { original, pct, stamp, usd, type Seen } from './model'
import HourBars from './HourBars.vue'
import { endpoint, useRead } from './query'

const props=defineProps<{path:string;query:Record<string,string|number|undefined>;initialDay?:string}>()
const day=ref(props.initialDay||'')
const metrics=[
  {key:'spend',label:'花费',money:true,color:'#2b85e4'},
  {key:'clicks',label:'点击',money:false,color:'#0d9488'},
  {key:'impressions',label:'曝光',money:false,color:'#6366f1'},
  {key:'orders',label:'订单',money:false,color:'#ea580c'},
  {key:'sales',label:'广告销售额',money:true,color:'#059669'},
] as const
const index=ref(0)
const metric=computed(()=>metrics[index.value])
const source=computed(()=>endpoint(props.path,{...props.query,day:day.value}))
const {data,busy,issue,denied,load}=useRead<Seen>(source)
const hours=Array.from({length:24},(_,hour)=>hour)
const budgets=computed(()=>hours.flatMap(hour=>{
  const rows=data.value?.budget.filter(p=>p.hour===hour) || []
  return rows.length?rows.map(row=>({hour,value:row.value,caption:stamp(row.at)+' '+(row.at?.slice(-6)||'')})):
    [{hour,value:null,caption:'缺少观测'}]
}))
const actual=computed(()=>hours.map(hour=>{
  const entry=data.value?.items.find(x=>x.hour===hour)
  const caption=entry?.clock_issue==='ambiguous_fall_hour'?'回拨小时，来源未标明偏移':
    entry?.clock_issue==='nonexistent_spring_hour'?'夏令时缺少该小时':''
  return {hour,value:entry?.[metric.value.key],caption}
}))
const ranges=[
  ['base_bid','基准竞价'],['base_top_percentage','搜索顶部'],['base_product_page_percentage','商品页'],
  ['base_rest_search_percentage','其他位置'],
]
const extra=computed(()=>ranges.filter(([key])=>original(data.value?.template_fields?.[key])))
</script>

<template>
  <div class="stack">
    <div class="toolbar">
      <label>观测日期
        <input type="date" :value="day || data?.day" :min="query.start_date" :max="query.end_date"
          @change="day=($event.target as HTMLInputElement).value"/>
      </label>
      <button v-for="date in data?.recent_days" :key="date" class="btn sm" :aria-pressed="data?.day===date"
              @click="day=date">{{date.slice(5)}}</button>
      <button class="btn sm ghost" v-if="day && issue" @click="day=''">最近可用日</button>
    </div>
    <StateFeedback v-if="busy" state="loading"/>
    <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
    <template v-else-if="data">
      <section class="panel">
        <div class="panel-head">
          <div>
            <h3>24 小时活动预算 <span class="badge">美西观测</span></h3>
            <p>{{data.template || '未取得当日模板绑定'}} · 同小时多次观测独立展示</p>
          </div>
          <div class="money">
            <span>基准预算 <b>{{usd(data.base_budget)}}</b></span>
            <span>观测日预算 <b>{{usd(data.daily_budget)}}</b></span>
          </div>
        </div>
        <HourBars label="观测日预算" :points="budgets" money color="#0d9488"/>
        <div class="toolbar foot">
          <span v-for="[key,field] in extra" :key="key" class="badge">{{field}} {{key==='base_bid'?usd(data.template_fields?.[key]):pct(data.template_fields?.[key])}}</span>
          <small class="muted">日预算按观测时点展示，不累加各小时金额。</small>
        </div>
      </section>
      <section class="panel">
        <div class="panel-head">
          <div>
            <h3>24 小时广告组实际表现</h3>
            <p>沿用领星小时标签，未注明时区和归因窗。</p>
          </div>
          <div class="toolbar">
            <button v-for="(choice,i) in metrics" :key="choice.key" class="btn sm" :aria-pressed="i===index"
                    @click="index=i">{{choice.label}}</button>
          </div>
        </div>
        <HourBars :label="metric.label" :points="actual" :money="metric.money" :color="metric.color"/>
        <small class="muted">缺失小时保留空白。两图只做并列参考，不能从小时标签推断调价效果。</small>
      </section>
      <details class="panel">
        <summary>实际预算变更记录 <span class="badge">{{data.events.length}} 条</span></summary>
        <p v-if="data.note" class="muted">{{data.note}}</p>
        <div v-if="data.events.length" class="table-wrap">
          <table><thead><tr><th>发生时刻（美西）</th><th>来源</th><th>调整前</th><th>调整后</th></tr></thead>
            <tbody><tr v-for="(e,i) in data.events" :key="i">
              <td>{{stamp(e.at)}}</td><td>{{e.source||'--'}}</td><td>{{usd(e.before)}}</td><td>{{usd(e.after)}}</td>
            </tr></tbody>
          </table>
        </div>
        <p v-else class="muted">未取得当日真实变更记录。</p>
      </details>
    </template>
  </div>
</template>

<style scoped>
.panel{padding:15px 17px}
.panel-head{margin-bottom:10px}
.stack{gap:12px}
.money{display:flex;gap:16px;color:var(--muted);font-size:12px}
.money b{font-size:15px;color:var(--accent);margin-left:4px}
button[aria-pressed=true]{border-color:var(--aqua);background:var(--tint);color:var(--accent)}
.foot{padding-top:4px}
summary{cursor:pointer;font-weight:600}
details p{margin-block:8px}
</style>
