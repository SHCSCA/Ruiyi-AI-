<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import { display, stamp, type Activity } from './model'
import { useRows } from './query'
import Pager from './Pager.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
const props=defineProps<{path:string;query:Record<string,string|number|undefined>;activityOnly?:boolean}>()
const actions=[
  ['all','全部动作'],['budget','改预算'],['bid','调竞价'],['negative','否定词与否定商品'],
  ['state','启停'],['placement','广告位'],['name','名称修改'],
].map(([value,label])=>({value,label}))
const selection=ref('all')
const day=ref('')
watch([()=>props.query.start_date,()=>props.query.end_date],()=>{day.value=''})
const params=computed(()=>({...props.query,action:selection.value,day:day.value}))
const {data,busy,current,issue,denied,go,load}=useRows<Activity>(computed(()=>props.path),params)
function translated(v:Activity['before']) {
  if (v==null || v==='') return '—'
  const text=String(v)
  return display[text.toUpperCase()] || text.replace(/\b[A-Z_]{3,}\b/g,code=>display[code] || '待核实')
}
function variant(name:string) {
  if (/否/.test(name)) return 'danger'
  if (/预算/.test(name)) return 'info'
  return /竞价/.test(name)?'success':''
}
function reset() {
  selection.value='all'
  day.value=''
}
</script>
<template>
  <div class="stack panel">
    <div class="panel-head">
      <div>
        <h3>{{activityOnly?'广告活动操作时间轴':'广告活动与组操作时间轴'}}</h3>
        <p>按美西发生时间倒序，未确认的前值或操作保留为空。</p>
      </div>
      <label class="toolbar">操作日
        <input type="date" v-model="day" :min="query.start_date" :max="query.end_date"/>
        <button v-if="day" class="btn ghost sm" @click="day=''">全部日期</button>
      </label>
    </div>
    <div class="toolbar">
      <SegmentedControl label="操作类型" :model-value="selection" :options="actions" @update:model-value="selection=String($event)"/>
    </div>
    <div v-if="data?.note" class="notice warning">{{data.note}}</div>
    <StateFeedback v-if="busy&&!data" state="loading"/>
    <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
    <StateFeedback v-else-if="!data?.items.length" state="empty" message="当前条件没有已核实的操作记录。">
      <button v-if="day||selection!=='all'" @click="reset">重置筛选</button>
    </StateFeedback>
    <template v-else>
      <ol class="refresh-content" :class="{'is-refreshing':busy}" :aria-busy="busy">
        <li v-for="(item,i) in data.items" :key="i">
          <time class="mono">{{ stamp(item.at) }}</time>
          <span class="badge" :class="variant(item.action)">{{item.action}}</span>
          <div>
            <strong>{{/^[0-9]+$/.test(item.object||'')?'广告对象':item.object || '—'}}</strong>
            <p><span>{{translated(item.before)}}</span> → <b>{{translated(item.after)}}</b></p>
            <small v-if="item.is_dedup_folded" class="badge info">已折叠 · 含 {{ item.raw_log_count }} 条领星原始日志</small>
          </div>
        </li>
      </ol>
      <Pager :result="data" :locked="!current" @go="go"/>
    </template>
  </div>
</template>
<style scoped>
button[aria-pressed=true]{border-color:var(--aqua);background:var(--tint);color:var(--accent)}
ol{padding:0 0 0 18px;list-style:none;margin:0}
li{position:relative;display:grid;gap:8px 14px;grid-template-columns:150px 92px 1fr;align-items:start;border-left:1px solid var(--line);padding:11px 15px 16px}
li::before{position:absolute;content:'';width:9px;height:9px;left:-5px;top:17px;border-radius:50%;background:var(--brand);box-shadow:0 0 0 4px var(--tint)}
time,p span{color:var(--muted);font-size:12px}
li .badge{justify-self:start}
li b{color:var(--accent)}
li p{margin-block:4px}
li div{min-width:0;overflow-wrap:anywhere}
@media (max-width:760px){li{grid-template-columns:145px 1fr}li div{grid-column:1/-1}}
</style>
