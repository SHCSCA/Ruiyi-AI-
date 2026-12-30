<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { can } from '../api'
import { vSlide } from '../motion'
import { useOps } from '../ops/context'
import StateFeedback from '../components/StateFeedback.vue'
import { campaignName, groupName, label, usd, pct, number, productParams, type Term } from './model'
import { dailyCalendar, dailyLines, dailyStatus, sameDays, selectedDays, type DayFilter } from './termDays'
import { useRows } from './query'
import Pager from './Pager.vue'

const props=defineProps<{row:Term;mode:'daily'|'compare';window:number;locked?:boolean;direct?:boolean}>()
const emit=defineEmits<{jump:[item:Term,day?:string];close:[]}>()
const ops=useOps()
const path=computed(()=>'groups/'+encodeURIComponent(props.row.group_id)+'/terms')
const params=computed(()=>({...ops.range,...productParams(ops.selection),
  campaign_id:props.row.campaign_id,term:props.row.term,
  mode:props.direct&&props.mode==='daily'?'compare_daily':props.mode,window:props.window}))
// TermGrid keys this component by mode. A year of daily data fits in one bounded request.
const {data,busy,issue,denied,current,load,go,exporting,downloading,save,error,stopDownload}=
  useRows<Term>(path,params,props.mode==='daily'?366:50)
const calendar=computed(()=>props.mode==='daily' && data.value ? dailyCalendar(data.value) : null)
const selected=ref<DayFilter>('all')
const expanded=ref(new Set<string>())
const scroll=ref<HTMLDivElement>()
const chosen=computed(()=>selectedDays(calendar.value?.rows??[],selected.value))
const lines=computed(()=>dailyLines(chosen.value,expanded.value))
const disabled=computed(()=>props.locked || !current.value || downloading.value)
const exportHint=computed(()=>'按当前筛选逐日导出 '+chosen.value.length+' 天，包含折叠日期')
const metrics=new WeakMap<Term,string[]>()
function cells(row:Term) {
  const previous=metrics.get(row)
  if (previous) return previous
  const values=[number(row.impressions),number(row.clicks),usd(row.spend),number(row.orders),usd(row.sales),pct(row.acos)]
  metrics.set(row,values)
  return values
}
function filter(key:DayFilter) {
  if (disabled.value) return
  selected.value=selected.value===key?'all':key
  stopDownload()
  if (scroll.value) scroll.value.scrollTop=0
}
function toggle(key:string) {
  if (expanded.value.has(key)) expanded.value.delete(key)
  else expanded.value.add(key)
}
function openDay(line:ReturnType<typeof dailyLines>[number]) {
  if (!disabled.value && line.kind==='day' && line.row.missing_reason!=='unverified_group') {
    emit('jump',props.row,line.row.day)
  }
}
function download() {
  if (disabled.value || !calendar.value || !chosen.value.length) return
  const days=chosen.value
  void save('搜索词每日表现',selected.value==='all'?undefined:{
    dayStatus:selected.value,matches:page=>sameDays(days,page),
  })
}
watch(()=>[props.row.term,props.row.campaign_id,props.row.group_id,props.window,ops.range.start_date,
           ops.range.end_date,ops.range.category,ops.selection.parent_asin,ops.selection.child_asin],()=>{
  selected.value='all'
  expanded.value.clear()
  if (scroll.value) scroll.value.scrollTop=0
})
watch(calendar,next=>{
  if (next && !next.choices.some(c=>c.key===selected.value && c.count)) selected.value='all'
})
</script>
<template>
  <section class="history panel stack" :class="{'is-refreshing':busy&&data}" :aria-busy="busy||downloading"
           :data-term-mode="mode">
    <div class="panel-head">
      <div class="heading">
        <h3>{{row.term}} · {{mode==='daily'?'每日表现':'跨组同名词对比'}}</h3>
        <small v-if="calendar" class="muted" data-first-seen>首次出现于 {{calendar.first}}</small>
      </div>
      <div class="toolbar">
        <button v-if="calendar && can('export:csv')" type="button" class="btn sm" data-export-daily
                :disabled="disabled||!exporting||!chosen.length" :title="exportHint" @click="download">
          {{downloading?'正在导出…':'导出每日 CSV'}}
        </button>
        <button v-if="can('ads:read') && mode==='daily'" class="btn sm primary" :disabled="disabled"
                @click="emit('jump',row)">进入来源活动 / 广告组 ›</button>
        <button class="btn sm" @click="emit('close')">收起</button>
      </div>
    </div>
    <div v-if="calendar" v-slide class="slide-track slide-pill choices" role="group"
         aria-label="按每日状态筛选" data-day-filters>
      <button v-for="option in calendar.choices" :key="option.key" type="button"
              :aria-pressed="selected===option.key" :data-day-filter="option.key"
              :disabled="disabled||!option.count" @click="filter(option.key)">{{option.label}}</button>
    </div>
    <div v-if="error" class="notice warning toolbar" role="alert">
      {{error}} <button class="btn sm" :disabled="disabled" @click="stopDownload();load()">重新读取</button>
    </div>
    <p v-if="data?.note" class="muted note">{{ data.note }}</p>
    <StateFeedback v-if="busy&&!data" state="loading"/>
    <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
    <StateFeedback v-else-if="!data?.items.length" state="empty"
                   :title="mode==='daily'?'所选日期内没有该词的表现明细':'没有可对比的广告组'"/>
    <StateFeedback v-else-if="mode==='daily'&&!calendar" state="error" title="每日表现与日期分类不一致"
                   message="请重新读取后再核对或导出。" @retry="load"/>
    <template v-else>
      <div ref="scroll" class="table-wrap">
        <table :aria-label="mode==='daily'?'搜索词每日表现':'跨组同名词对比'">
          <thead><tr><th>{{mode==='daily'?'美西日期':'广告组'}}</th><th v-if="mode==='daily'">状态</th>
            <th class="num">曝光</th><th class="num">点击</th><th class="num">花费</th>
            <th class="num">订单</th><th class="num">销售额</th><th class="num">ACOS</th>
            <th v-if="mode==='compare'||can('ads:read')">{{mode==='daily'?'操作':'来源'}}</th></tr></thead>
          <tbody v-if="mode==='daily'" :key="selected" class="daily">
            <template v-for="line in lines" :key="line.key">
              <tr v-if="line.kind==='range'" class="range-row">
                <td :colspan="can('ads:read')?9:8">
                  <button type="button" data-before-toggle :aria-expanded="expanded.has(line.key)"
                          :disabled="disabled" @click="toggle(line.key)">
                    <span class="arrow" aria-hidden="true">›</span>
                    <span>{{line.start}} 至 {{line.end}}（{{line.count}} 天）</span>
                    <span>该词首次出现于 {{line.firstSeen}}，此前未产生记录</span>
                    <span class="action">{{expanded.has(line.key)?'收起日期':'点击展开'}}</span>
                  </button>
                </td>
              </tr>
              <tr v-else :data-day-status="line.row.status" :data-day="line.row.day">
                <td>{{line.row.day}}</td>
                <td><span class="badge" :class="{warning:line.row.status==='missing_report'}">
                  {{dailyStatus(line.row)}}
                </span></td>
                <td v-for="(value,i) in cells(line.row)" :key="i" class="num">{{value}}</td>
                <td v-if="can('ads:read')">
                  <span v-if="line.row.missing_reason==='unverified_group'" class="muted">—</span>
                  <button v-else class="btn sm ghost" :disabled="disabled"
                          @click="openDay(line)">查看当日操作 ›</button>
                </td>
              </tr>
            </template>
          </tbody>
          <tbody v-else>
            <tr v-for="d in data.items" :key="d.campaign_id+'/'+d.group_id">
              <td class="names">
                <strong :title="groupName(d)+' · '+d.group_id">{{groupName(d)}}</strong>
                <small :title="campaignName(d)+' · '+d.campaign_id">{{campaignName(d)}}</small>
              </td>
              <td v-for="(value,i) in cells(d)" :key="i" class="num">{{value}}</td>
              <td>
                <button v-if="can('ads:read')" class="btn sm ghost" :disabled="disabled"
                        @click="emit('jump',d)">进入来源组 ›</button>
                <span v-else class="badge">{{d.shared?'整组混投':label(d.status)}}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <Pager v-if="mode==='compare' && data.total>data.page_size" :result="data" :locked="disabled" @go="go"/>
    </template>
  </section>
</template>
<style scoped>
.history{padding:14px;width:min(100%,max(300px,calc(100vw - 385px)));position:sticky;left:14px;gap:9px}
.heading{display:flex;align-items:baseline;flex-wrap:wrap;gap:3px 12px;min-width:0}
.heading h3,.note,.notice{white-space:normal;overflow-wrap:anywhere}
.heading h3{min-width:0}
.choices{align-self:flex-start}
.choices button[data-day-filter=missing_report]{color:var(--warning)}
.choices button[data-day-filter=missing_report][aria-pressed=true]{background:var(--warning-tint)}
.choices button[data-day-filter=zero_activity]{color:var(--muted)}
.choices button[data-day-filter=zero_activity][aria-pressed=true]{color:var(--secondary)}
.names{min-width:180px;max-width:270px}
.names strong,.names small{display:block;text-overflow:ellipsis;overflow:hidden}
.names small{color:var(--muted)}
.table-wrap{max-height:clamp(210px,29dvh,330px);scrollbar-gutter:stable}
td,th{padding:6px 9px;font-size:12px}
.daily{animation:fade-back var(--t-instant) var(--ease-out)}
.daily .badge{white-space:nowrap}
.daily [data-day-status=active] .badge{background:var(--tint);color:var(--accent)}
.daily [data-day-status=zero_activity] td,.daily [data-day-status=before_first_seen] td,
.daily [data-day-status=missing_report] td.num{color:var(--muted)}
.daily [data-day-status=zero_activity] .badge,.daily [data-day-status=before_first_seen] .badge{
  color:var(--muted);background:var(--subtle)}
.daily [data-day-status=zero_activity] .btn:not(:hover),.daily [data-day-status=before_first_seen] .btn:not(:hover){
  color:var(--muted)}
.range-row td{padding:0}
.range-row button{width:100%;border:none;border-radius:0;justify-content:start;padding:8px 10px;
  white-space:normal;text-align:left;flex-wrap:wrap;gap:4px 10px;background:var(--subtle);
  color:var(--secondary);font-weight:500;font-size:12px;outline-offset:-3px}
.range-row button:enabled:hover{background:var(--tint)}
.range-row button:enabled:active{scale:.995}
.range-row .action{margin-left:auto;color:var(--accent);font-weight:600}
.range-row .arrow{font-size:17px;transition:transform var(--fast)}
.range-row button[aria-expanded=true] .arrow{transform:rotate(90deg)}
@media(max-width:1350px){td,th{padding:5px 6px}.daily .btn.sm{padding-inline:4px}}
@media(max-width:850px){.history{width:min(100%,calc(100vw - 93px));padding:10px;left:6px}}
</style>
