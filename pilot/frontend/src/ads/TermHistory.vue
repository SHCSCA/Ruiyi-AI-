<script setup lang="ts">
import { computed } from 'vue'
import { can } from '../api'
import { useOps } from '../ops/context'
import StateFeedback from '../components/StateFeedback.vue'
import { campaignName, groupName, label, usd, pct, number, productParams, type Term } from './model'
import { useRows } from './query'
import Pager from './Pager.vue'

const props=defineProps<{row:Term;mode:'daily'|'compare';window:number;locked?:boolean;direct?:boolean}>()
defineEmits<{jump:[item:Term,day?:string];close:[]}>()
const ops=useOps()
const path=computed(()=>'groups/'+encodeURIComponent(props.row.group_id)+'/terms')
const params=computed(()=>({...ops.range,...productParams(ops.selection),
  campaign_id:props.row.campaign_id,term:props.row.term,
  mode:props.direct&&props.mode==='daily'?'compare_daily':props.mode,window:props.window}))
const {data,busy,issue,denied,current,load,go}=useRows<Term>(path,params,50)
const calendar=computed(()=>props.mode==='daily'?data.value?.calendar:undefined)
</script>
<template>
  <section class="history panel stack" :class="{'is-refreshing':busy&&data}" :aria-busy="busy">
    <div class="panel-head">
      <h3>{{row.term}} · {{mode==='daily'?'每日表现':'跨组同名词对比'}}</h3>
      <div class="toolbar">
        <button v-if="can('ads:read') && mode==='daily'" class="btn sm primary" :disabled="locked||!current"
                @click="$emit('jump',row)">进入来源活动 / 广告组 ›</button>
        <button class="btn sm" @click="$emit('close')">收起</button>
      </div>
    </div>
    <div v-if="calendar" class="dates muted" aria-label="搜索词日期分类">
      <span :title="calendar.observed.join('、')">首次有记录 {{calendar.first_seen}}</span>
      <span v-if="calendar.before_first.length" :title="calendar.before_first.join('、')">此前未出现 {{calendar.before_first.length}} 天</span>
      <span v-if="calendar.verified_zero.length" :title="calendar.verified_zero.join('、')">已核实为零 {{calendar.verified_zero.length}} 天</span>
      <span v-if="calendar.intraday.length" :title="calendar.intraday.join('、')">今日数据更新中</span>
      <details v-if="calendar.unverified.length">
        <summary>另有 {{calendar.unverified.length}} 天待核实</summary>
        <div>报表或广告组归属尚未核实，未计入零值。{{calendar.unverified.join('、')}}</div>
      </details>
    </div>
    <p v-if="data?.note" class="muted">{{ data.note }}</p>
    <StateFeedback v-if="busy&&!data" state="loading"/>
    <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
    <StateFeedback v-else-if="!data?.items.length" state="empty"
                   :title="mode==='daily'?'所选日期内没有该词的表现明细':'没有可对比的广告组'"/>
    <template v-else>
      <div class="table-wrap">
        <table :aria-label="mode==='daily'?'搜索词每日表现':'跨组同名词对比'">
          <thead><tr><th>{{mode==='daily'?'美西日期':'广告组'}}</th><th class="num">曝光</th><th class="num">点击</th>
            <th class="num">花费</th><th class="num">订单</th><th class="num">销售额</th><th class="num">ACOS</th><th>{{mode==='daily'?'操作':'来源'}}</th></tr></thead>
          <tbody>
            <tr v-for="(d,i) in data.items" :key="i">
              <td v-if="mode==='daily'" :title="d.status==='verified_zero'?'该日已核实，未产生该词的表现记录':undefined">{{d.day}}</td>
              <td v-else class="names">
                <strong :title="groupName(d)+' · '+d.group_id">{{groupName(d)}}</strong>
                <small :title="campaignName(d)+' · '+d.campaign_id">{{campaignName(d)}}</small>
              </td>
              <td class="num">{{number(d.impressions)}}</td><td class="num">{{number(d.clicks)}}</td>
              <td class="num">{{usd(d.spend)}}</td><td class="num">{{number(d.orders)}}</td>
              <td class="num">{{usd(d.sales)}}</td><td class="num">{{pct(d.acos)}}</td>
              <td>
                <button v-if="can('ads:read')" class="btn sm ghost"
                    :disabled="locked||!current" @click="$emit('jump',d,mode==='daily'?d.day:undefined)">{{mode==='daily'?'查看当日操作 ›':'进入来源组 ›'}}</button>
                <span v-else class="badge">{{d.status==='verified_zero'?'已核实为零':d.shared?'整组混投':label(d.status)}}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <Pager v-if="data.total>data.page_size" :result="data" :locked="locked||!current" @go="go"/>
    </template>
  </section>
</template>
<style scoped>
.history{padding:15px;width:min(100%,max(300px,calc(100vw - 385px)));position:sticky;left:14px}
.dates{display:flex;flex-wrap:wrap;gap:6px 18px;align-items:baseline;font-size:12px}
.dates details{min-width:0;overflow-wrap:anywhere}
.dates summary{cursor:pointer;color:var(--accent)}
.dates details[open] div{margin-top:6px;line-height:1.6}
.names{min-width:180px;max-width:270px}
.names strong,.names small{display:block;text-overflow:ellipsis;overflow:hidden}
.names small{color:var(--muted)}
.history h3{overflow-wrap:anywhere;white-space:normal}
.table-wrap{max-height:260px}
td,th{padding:6px 9px;font-size:12px}
@media(max-width:850px){.history{width:min(100%,calc(100vw - 93px));padding:10px;left:6px}}
</style>
