<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import { display, stamp, type Activity } from './model'
import { useRows } from './query'
import Pager from './Pager.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
import ControlSummaryBar from './ControlSummaryBar.vue'
import { money } from '../alerts/budget'
const props=defineProps<{path:string;query:Record<string,string|number|undefined>;activityOnly?:boolean}>()
const actions=[
  ['all','全部动作'],['budget','改预算'],['bid','调竞价'],['negative','否定词与否定商品'],
  ['state','启停'],['placement','广告位'],['name','名称修改'],
].map(([value,label])=>({value,label}))
const selectedConflicts=ref(false)
const selection=ref('all')
const day=ref('')
watch([()=>props.query.start_date,()=>props.query.end_date],()=>{day.value=''})
const params=computed(()=>({...props.query,action:selection.value,day:day.value,
  only_conflict:selectedConflicts.value?'1':undefined}))
const {data,busy,current,issue,denied,go,load}=useRows<Activity>(computed(()=>props.path),params)
function translated(v:Activity['before'],action='') {
  if (v==null || v==='') return '—'
  const text=String(v)
  if(/预算/.test(action)&&/^\d+(?:\.\d+)?$/.test(text))return money(text)
  return display[text.toUpperCase()] || text.replace(/\b[A-Z_]{3,}\b/g,code=>display[code] || '待核实')
}
function variant(name:string) {
  if (/否/.test(name)) return 'danger'
  if (/预算/.test(name)) return 'info'
  return /竞价/.test(name)?'success':''
}
function reset() {
  selectedConflicts.value=false
  selection.value='all'
  day.value=''
}
</script>
<template>
  <div class="stack panel timeline-panel">
    <div class="panel-head">
      <div>
        <h3>{{activityOnly?'广告活动操作时间轴':'广告活动与组操作时间轴'}}</h3>
        <p>按美西发生时间倒序，未确认的前值或操作保留为空。</p>
      </div>
      <button type="button" id="only-conflict" v-if="data?.control_summary||selectedConflicts"
              class="btn sm" :aria-pressed="selectedConflicts" @click="selectedConflicts=!selectedConflicts">
        只看存在覆盖/冲突
      </button>
      <label class="toolbar">操作日
        <input type="date" v-model="day" :min="query.start_date" :max="query.end_date"/>
        <button v-if="day" class="btn ghost sm" @click="day=''">全部日期</button>
      </label>
    </div>
    <div class="toolbar">
      <SegmentedControl label="操作类型" :model-value="selection" :options="actions" @update:model-value="selection=String($event)"/>
    </div>
    <ControlSummaryBar v-if="data?.control_summary" class="refresh-content" :class="{'is-refreshing':busy}"
                       :aria-busy="busy" :summary="data.control_summary"/>
    <div v-if="data?.note" class="notice warning">{{data.note}}</div>
    <StateFeedback v-if="busy&&!data" state="loading"/>
    <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
    <StateFeedback v-else-if="!data?.items.length" state="empty"
                   :message="selectedConflicts?'当前条件下未见同字段覆盖冲突。':'当前条件没有已核实的操作记录。'">
      <button v-if="day||selection!=='all'||selectedConflicts" @click="reset">重置筛选</button>
    </StateFeedback>
    <template v-else>
      <ol class="refresh-content timeline" :class="{'is-refreshing':busy}" :aria-busy="busy">
        <li v-for="(item,i) in data.items" :key="i" :class="{verified:item.verification,conflict:item.verification?.conflict}">
          <div v-if="item.verification" class="tl-card">
            <div class="tl-top">
              <time class="mono">{{stamp(item.at)}}</time>
              <span class="badge" :class="{info:item.verification.source_label==='网页手动'}">
                {{item.verification.source_label}}
              </span>
              <span class="badge">{{item.action}}</span>
              <span v-if="item.verification.conflict" class="badge warning">同字段被覆盖</span>
            </div>
            <p class="tl-val">
              <strong>{{/^[0-9]+$/.test(item.object||'')?'广告对象':item.object || '—'}}</strong>
              <span>{{translated(item.before,item.action)}}</span> → <b>{{translated(item.after,item.action)}}</b>
            </p>
            <small v-if="item.is_dedup_folded" class="badge info">已折叠 · 含 {{ item.raw_log_count }} 条领星原始日志</small>
            <div class="tl-meta">
              <p class="verify-strip" :class="item.verification.verify_status">{{item.verification.verify_text}}</p>
              <span class="tl-note">{{item.verification.followup_note}}</span>
            </div>
          </div>
          <template v-else>
            <time class="mono">{{ stamp(item.at) }}</time>
            <span class="badge" :class="variant(item.action)">{{item.action}}</span>
            <div>
              <strong>{{/^[0-9]+$/.test(item.object||'')?'广告对象':item.object || '—'}}</strong>
              <p><span>{{translated(item.before)}}</span> → <b>{{translated(item.after)}}</b></p>
              <small v-if="item.is_dedup_folded" class="badge info">已折叠 · 含 {{ item.raw_log_count }} 条领星原始日志</small>
            </div>
          </template>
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
li.verified{display:block;padding:0 0 14px 16px}
li.verified:last-child{border-color:transparent;padding-bottom:0}
li.verified::before{top:14px}
li.conflict::before{background:var(--warning);box-shadow:0 0 0 4px var(--warning-tint)}
.tl-card{background:var(--subtle);border:1px solid var(--line);border-radius:9px;padding:10px 12px}
.conflict .tl-card{border-color:color-mix(in srgb,var(--warning) 42%,var(--line))}
.tl-top{display:flex;align-items:center;flex-wrap:wrap;gap:7px}
.tl-val{margin-block:6px}
.tl-val strong{margin-right:10px}
.tl-meta{display:grid;gap:4px;font-size:12px;color:var(--secondary);padding-top:7px;border-top:1px dashed var(--line)}
.tl-note{color:var(--muted);font-size:11.5px}
.verify-strip{margin:0;font-weight:600}
.verify-strip.ok{color:var(--success)}
.verify-strip.warn{color:var(--warning)}
#only-conflict{margin-left:auto}
#only-conflict[aria-pressed=true]{border-color:var(--warning);color:var(--warning);background:var(--warning-tint)}
@media(max-width:760px){
  li{grid-template-columns:145px 1fr}li div{grid-column:1/-1}
  .timeline-panel{padding:12px;gap:12px}
  #only-conflict{margin:0}
}
@media(max-width:540px){
  .timeline-panel .panel-head{gap:8px}
  .timeline-panel label{flex-wrap:wrap;gap:4px;font-size:12px}
  .timeline-panel label input{font-size:12px}
  .timeline-panel ol{padding-left:7px}
  .timeline-panel :deep(.pager){display:grid;grid-template-columns:minmax(0,1fr) auto auto auto;padding-bottom:14px}
  .timeline-panel :deep(.pager>.toolbar){grid-column:2/-1;justify-self:end;margin-right:0}
  .timeline-panel :deep(.pager>button:first-of-type){grid-column:2}
  .timeline-panel :deep(.pager>button),.timeline-panel :deep(.pager>span:last-of-type){white-space:nowrap}
  li.verified{padding-left:10px}
  .tl-card{padding:9px}.tl-top{gap:4px}.tl-top time{width:100%}
  .tl-val strong{display:block;margin-bottom:4px}
}
</style>
