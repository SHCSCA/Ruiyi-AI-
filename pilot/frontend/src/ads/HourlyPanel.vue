<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import InfoTip from '../components/InfoTip.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
import { original, pct, stamp, usd, type Seen } from './model'
import HourBars from './HourBars.vue'
import { endpoint, useRead } from './query'

const props=defineProps<{path:string;query:Record<string,string|number|undefined>;initialDay?:string}>()
const inRange=(value?:string)=>!!value&&value>=String(props.query.start_date)&&value<=String(props.query.end_date)
const day=ref(inRange(props.initialDay)?props.initialDay!:'')
watch([()=>props.query.group_id,()=>props.query.start_date,()=>props.query.end_date],()=>{day.value=''})
const metrics=[
  {key:'spend',label:'花费',money:true,color:'#2b85e4'},
  {key:'clicks',label:'点击',money:false,color:'#0d9488'},
  {key:'impressions',label:'曝光',money:false,color:'#6366f1'},
  {key:'orders',label:'订单',money:false,color:'#ea580c'},
  {key:'sales',label:'广告销售额',money:true,color:'#059669'},
] as const
const index=ref(0)
const metric=computed(()=>metrics[index.value])
const choices=metrics.map(({label},value)=>({value,label}))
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
      <button v-for="date in data?.recent_days" :key="date" class="btn sm" :aria-pressed="data?.day===date" :disabled="busy"
              @click="day=date">{{date.slice(5)}}</button>
      <button class="btn sm ghost" v-if="day && issue" @click="day=''">最近可用日</button>
    </div>
    <StateFeedback v-if="busy&&!data" state="loading"/>
    <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
    <div v-else-if="data" class="stack refresh-content" :aria-busy="busy" :class="{'is-refreshing':busy}">
      <section class="panel">
        <div class="panel-head">
          <div>
            <h3>24 小时活动预算 <span class="badge">美西时间</span>
              <InfoTip text="每个点代表当时的日预算。同一小时如有多次记录会分别显示，不能按小时相加。"/>
            </h3>
            <p>{{data.template || '当日暂无可用分时模板'}}</p>
          </div>
          <div class="money">
            <span>基准预算 <b>{{usd(data.base_budget)}}</b></span>
            <span>观测日预算 <b>{{usd(data.daily_budget)}}</b></span>
          </div>
        </div>
        <HourBars label="观测日预算" :points="budgets" money color="#0d9488"/>
        <div class="toolbar foot">
          <span v-for="[key,field] in extra" :key="key" class="badge">{{field}} {{key==='base_bid'?usd(data.template_fields?.[key]):pct(data.template_fields?.[key])}}</span>
          <small v-if="!data.budget.length" class="muted">当日暂无预算记录</small>
        </div>
      </section>
      <section class="panel">
        <div class="panel-head">
          <div>
            <h3>24 小时广告组实际表现
              <InfoTip text="下图使用领星原有的小时标签。领星未注明时区和订单归因周期，缺失小时留空。对照预算时请留意，不能据此判断一次调价的效果。"/>
            </h3>
          </div>
          <SegmentedControl v-if="!data.hour_issue" label="分时表现指标" :model-value="index" :options="choices"
                            @update:model-value="index=Number($event)"/>
        </div>
        <p v-if="data.hour_issue==='negative_impressions'" class="notice warning" role="status">
          领星曝光数据异常，待核实。该组当天的小时明细暂不展示。
        </p>
        <HourBars v-else :label="metric.label" :points="actual" :money="metric.money" :color="metric.color"/>
      </section>
      <details class="panel">
        <summary><span class="arrow" aria-hidden="true">›</span>实际预算变更记录 <span class="badge">{{data.events.length}} 条</span></summary>
        <div v-if="data.events.length" class="table-wrap">
          <table><thead><tr><th>发生时刻（美西）</th><th>来源</th><th>调整前</th><th>调整后</th></tr></thead>
            <tbody><tr v-for="(e,i) in data.events" :key="i">
              <td>{{stamp(e.at)}}</td><td>{{e.source||'—'}}</td><td>{{usd(e.before)}}</td><td>{{usd(e.after)}}</td>
            </tr></tbody>
          </table>
        </div>
        <p v-else class="muted">未取得当日真实变更记录。</p>
      </details>
    </div>
  </div>
</template>

<style scoped>
.panel{padding:15px 17px}
.panel-head{margin-bottom:10px}
.stack{gap:12px}
.money{display:flex;gap:12px;flex-wrap:wrap;color:var(--muted);font-size:12px}
.money b{font-size:15px;color:var(--accent);margin-left:4px}
button[aria-pressed=true]{border-color:var(--aqua);background:var(--tint);color:var(--accent)}
.foot{padding-top:4px}
summary{cursor:pointer;font-weight:600;display:flex;align-items:center;gap:8px;list-style:none}
summary::-webkit-details-marker{display:none}
.arrow{font-size:20px;line-height:1;color:var(--accent);transition:transform var(--t-fast) var(--ease-out)}
details[open] .arrow{transform:rotate(90deg)}
details::details-content{opacity:0;transform:translateY(-4px);transition:opacity var(--t-panel-out) var(--ease-in),
  transform var(--t-panel-out) var(--ease-in),content-visibility var(--t-panel-out) allow-discrete}
details[open]::details-content{opacity:1;transform:none;transition-duration:var(--t-panel-in);transition-timing-function:var(--ease-out)}
@media(prefers-reduced-motion:reduce){details::details-content,details[open]::details-content{transition:none}}
details p{margin-block:8px}
</style>
