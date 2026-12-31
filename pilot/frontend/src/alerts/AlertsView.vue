<script setup lang="ts">
import { computed,ref,watch } from 'vue'
import { serverNow, useOps } from '../ops/context'
import { can, hasMenu } from '../api'
import { canReview, reviewSelection } from '../termsReview/review'
import { vSlide } from '../motion'
import { causeLabel,causeTone,money,direction } from './budget'
import StateFeedback from '../components/StateFeedback.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
import ProductIdentity from '../ops/ProductIdentity.vue'
import Pager from '../ads/Pager.vue'
import AlertParents from './AlertParents.vue'
import AlertSummary from './AlertSummary.vue'
import { showIncident,openPreferences } from './overlay'
import { categories,eligible,grouped,levels,queues,statuses,tones,type Queue } from './model'
import { useAlerts } from './store'
import { act } from './actions'
import { useQueue } from './list'

const alerts=useAlerts()
const ops=useOps()
const {filters,q,data,refresh,issue,busy,checked,expanded,loads,locked,favorites,hasFilter,rows,selectable,
  selected,pick,reset,choose,select,all,members,preview}=useQueue()
const tabs=computed(()=>(Object.keys(queues) as Queue[]).map(value=>({
  value,label:queues[value]+'  '+(data.value?.counts[value]??'—'),
})))
const selectPage=computed(()=>!!selected.value.length&&selected.value.length===Math.min(50,selectable.value.length))
const rising=computed(()=>data.value?.counts.budget_rising??0)
const hourly=computed(()=>rising.value>0 && rising.value===data.value?.counts.budget_hourly_rising)
const sortBudget=computed(()=>filters.queue==='pending' && (!!data.value?.counts.budget_pending||filters.rising))
const evidence=computed(()=>rows.value.some(({item})=>!!item.budget_evidence))
const updates=ref(false)
watch(()=>alerts.summary?.revision,(n,old)=>{
  if(!data.value||n===undefined||n===old||n===data.value.revision||busy.value)return
  const prefs=alerts.summary?.preferences
  const clock=new Intl.DateTimeFormat('en-GB',{timeZone:'Asia/Shanghai',hourCycle:'h23',hour:'2-digit',minute:'2-digit'}).format(new Date(serverNow()||Date.now()))
  if(prefs){
    const {quiet_start:start,quiet_end:end}=prefs
    if(start<end?clock>=start&&clock<end:start>end&&(clock>=start||clock<end))return
  }
  updates.value=true
})
watch(data,()=>{updates.value=false})
</script>

<template>
  <section class="stack center">
    <div class="panel-head">
      <div><h1>异常预警中心</h1>
        <p>只展示您负责产品的广告异常 · 仅提醒排查，不会自动改价、调预算或否词</p>
      </div>
      <div class="toolbar">
        <button class="btn sm" @click="openPreferences">提醒偏好</button>
        <a class="btn sm ghost" v-if="alerts.admin&&hasMenu('/admin/audit')" href="/admin/audit#alert-rules">预警规则配置 ›</a>
      </div>
    </div>
    <AlertSummary v-if="data" :counts="data.counts" :health="data.health" :queue="filters.queue"
                  :severity="filters.severity" @pick="pick"/>
    <div class="panel report" :class="{'is-refreshing':busy&&!!data}" :aria-busy="busy">
      <div class="controls">
        <div class="toolbar">
          <SegmentedControl label="预警状态" :model-value="filters.queue" :options="tabs" @update:model-value="pick"/>
          <input type="search" v-model="q" maxlength="200" aria-label="搜索异常" placeholder="搜产品 ASIN、活动名或搜索词…">
        </div>
        <div class="toolbar">
          <AlertParents :selected="filters.parent?[filters.parent]:[]" @pick="filters.parent=$event[0]||'';filters.watched=false"/>
          <button v-if="favorites" class="btn sm" :aria-pressed="filters.watched"
                  @click="filters.watched=!filters.watched;filters.parent=''">只看关注</button>
          <select v-if="filters.queue!=='growth'" aria-label="异常级别" v-model="filters.severity">
            <option value="">全部级别</option><option value="P0">仅看紧急</option><option value="P1">仅看一般</option>
          </select>
          <select v-if="filters.queue!=='growth'" aria-label="异常类型" v-model="filters.category">
            <option value="">全部异常类型</option>
            <option v-for="(label,key) in categories" :key="key" :value="key">{{label}}</option>
          </select>
          <button v-if="hasFilter" class="btn sm ghost" @click="reset">清除筛选</button>
          <button v-if="updates" :disabled="locked" class="btn sm ghost update" @click="refresh++">有新变化，点击更新</button>
          <span v-else-if="!sortBudget" class="muted order">按紧急程度与最新时间排序</span>
        </div>
        <div class="toolbar budget-tools" v-if="sortBudget">
          <div v-slide class="slide-track slide-pill" role="group" aria-label="预算预警排序">
            <button id="sort-smart" type="button" :aria-pressed="filters.sort==='priority'"
                    @click="filters.sort='priority'">按处置优先级（仍在花钱优先）</button>
            <button id="sort-level" type="button" :aria-pressed="filters.sort==='severity'"
                    @click="filters.sort='severity'">按原始紧急级别</button>
          </div>
          <button v-if="rising||filters.rising" type="button" class="btn sm" id="only-rising"
                  :aria-pressed="filters.rising" @click="filters.rising=!filters.rising">
            只看{{hourly?'近 1 小时':'两次观测间'}}仍在涨花费（{{rising}}）
          </button>
        </div>
      </div>
      <StateFeedback v-if="issue" state="error" :message="issue" @retry="refresh++"/>
      <StateFeedback v-else-if="!data" state="loading"/>
      <template v-else>
        <div class="table-wrap" :class="{'budget-list':evidence}">
          <table aria-label="异常预警">
            <thead>
              <tr>
                <th class="check">
                  <input type="checkbox" v-if="alerts.handle&&selectable.length" aria-label="勾选本页可处理提醒，最多 50 条"
                         :checked="selectPage" :indeterminate="!selectPage&&!!selected.length" :disabled="locked" @change="all">
                </th>
                <th class="product">产品与广告对象</th>
                <th>发生了什么</th>
                <th v-if="evidence" class="num change">花费增量</th>
                <th class="num measure">{{evidence?'当前数值 / 预算':'当前数值 / 参考标准'}}</th>
                <th class="num status">状态与操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="{item,member} in rows" :key="(member?'child-':'')+item.public_id"
                  :data-cause="item.budget_evidence?.cause_type"
                  :class="{member,'motion-row':member}" @click="!locked&&showIncident(item.public_id,members(item))">
                <td class="check" @click.stop>
                  <input type="checkbox" v-if="alerts.handle&&eligible(item)" :checked="checked.has(item.public_id)"
                         :disabled="locked" :aria-label="'选择 '+item.object" @change="select(item.public_id)">
                </td>
                <td>
                  <div v-if="grouped(item)" class="group">
                    <strong>同一分时模板</strong>
                    <button type="button" class="btn sm ghost" :aria-expanded="!!expanded[item.public_id]" :disabled="locked"
                            @click.stop="preview(item)">{{loads.has(item.public_id)?'正在展开…':expanded[item.public_id]?'收起':'展开'}} · {{item.member_count}} 个活动</button>
                  </div>
                  <template v-else>
                    <ProductIdentity v-if="!member&&item.parents.length===1" :asin="item.scene.child_asin||item.parents[0]"
                                     :size="32" :title="item.product"/>
                    <b class="clip" v-else>{{item.product}}</b>
                    <span class="muted clip" :title="item.object">{{item.object}}</span>
                  </template>
                </td>
                <td class="description">
                  <span class="badge" :class="tones[item.severity]">{{levels[item.severity]}}</span>
                  <template v-if="item.budget_evidence">
                    <span class="badge cause" :class="causeTone[item.budget_evidence.cause_type]">
                      {{causeLabel[item.budget_evidence.cause_type]}}
                    </span>
                    <b class="event explain">{{item.budget_evidence.verdict_title}}</b>
                    <p class="muted reason" :title="item.budget_evidence.verdict_body">{{item.budget_evidence.verdict_body}}</p>
                  </template>
                  <template v-else>
                    <b class="event">{{grouped(item)?'多个广告活动需要核对分时设置':item.title}}</b>
                    <p class="muted reason" :title="grouped(item)?undefined:item.reason">
                      {{grouped(item)?'展开预览前 5 个活动，查看全部可逐一处理。':item.reason}}
                    </p>
                    <button v-if="can('terms:read')&&canReview(item)" type="button" class="btn sm ghost" data-review-entry
                      :disabled="locked" @click.stop="ops.navigate('terms',reviewSelection(item))">查看近 30 天</button>
                  </template>
                </td>
                <td class="num change" v-if="evidence">
                  <template v-if="item.budget_evidence">
                    <small v-if="item.budget_evidence.prev&&item.budget_evidence.curr" class="muted">
                      {{item.budget_evidence.window_label}}
                    </small>
                    <strong class="spend-delta" :class="{rising:direction(item.budget_evidence.spend_delta)===1}">
                      {{money(item.budget_evidence.spend_delta,true)}}<span v-if="direction(item.budget_evidence.spend_delta)===0">（无新增）</span>
                    </strong>
                    <p class="muted" v-if="item.budget_evidence.prev&&item.budget_evidence.curr">
                      {{money(item.budget_evidence.prev.spend)}} → {{money(item.budget_evidence.curr.spend)}}
                    </p>
                  </template>
                  <span v-else class="muted">—</span>
                </td>
                <td class="num measure">
                  <template v-if="item.budget_evidence?.curr?.ratio">
                    <strong>{{item.budget_evidence.curr.ratio}}</strong>
                    <p class="muted">预算 {{money(item.budget_evidence.curr.budget)}}</p>
                    <small v-if="direction(item.budget_evidence.budget_delta)===-1" class="drop">↓ 预算下调</small>
                    <small v-else-if="direction(item.budget_evidence.budget_delta)===1" class="muted">↑ 预算上调</small>
                  </template>
                  <template v-else-if="!grouped(item)"><strong>{{item.actual||'—'}}</strong><p class="muted">{{item.standard||'—'}}</p></template>
                  <span v-else class="muted">按各活动分别核对</span>
                </td>
                <td class="num">
                  <span v-if="!grouped(item)" class="badge" :class="item.status==='revoked'?'info':item.status==='resolved'?'success':''">
                    {{item.severity==='OPP'&&item.status==='pending'?'放量机会':statuses[item.status]}}
                  </span>
                  <button class="btn sm ghost" :disabled="locked" @click.stop="showIncident(item.public_id,members(item))">
                    {{grouped(item)?'查看全部':'核查'}} ›
                  </button>
                </td>
              </tr>
              <tr v-if="!rows.length"><td class="empty" colspan="5" role="status">{{hasFilter?'当前条件下没有匹配记录。':'当前没有'+queues[filters.queue]+'记录。'}}</td></tr>
            </tbody>
          </table>
        </div>
        <div class="pages"><Pager :result="data" :locked="locked" @go="choose" /></div>
      </template>
    </div>
    <Transition name="floating">
      <aside v-if="alerts.handle&&selected.length" class="toolbar batch">
        <strong>已选 {{selected.length}} 条</strong>
        <button class="btn sm primary" v-if="filters.queue==='pending'" :disabled="locked" @click="act('followup',selected)">明天复查</button>
        <button class="btn sm" :disabled="locked" @click="act('snoozed',selected)">7 天内不再提醒</button>
        <button class="btn sm" @click="checked.clear()">取消</button>
      </aside>
    </Transition>
  </section>
</template>

<style scoped>
.center{gap:14px}
.panel-head{margin-bottom:0}
.report{padding:0}
.controls{padding:13px 16px;display:grid;gap:10px}
input[type=search]{margin-left:auto;width:min(240px,100%);min-height:32px;font-size:12px}
select{font-size:12px;min-height:28px;padding:3px 7px}
button[aria-pressed=true]{background:var(--tint);color:var(--accent)}
.order,.update{margin-left:auto}
.table-wrap{border-inline:none;border-radius:0;max-height:max(410px,calc(100dvh - 410px))}
table{min-width:825px;table-layout:fixed}
td,th{padding:11px 9px;font-size:12px;white-space:normal;overflow-wrap:anywhere}
th{padding-block:9px}
td.num:last-child,th.num:last-child{padding-right:14px}
tbody tr{cursor:pointer}
.check{text-align:center;width:41px;cursor:auto}
.check input{vertical-align:middle;cursor:pointer}
.product{width:26%}
.measure{width:18%}
.status{width:15%}
.clip,.reason{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;margin-top:4px}
.reason{-webkit-line-clamp:2}
.event{margin-left:6px;color:var(--text)}
.member td{background:var(--subtle);padding-block:7px}
.member td:nth-child(2){padding-left:25px}
.member:hover td{background:var(--tint)}
.group{display:grid;justify-items:start;gap:3px}
.empty{padding:34px;text-align:center;color:var(--muted);cursor:auto}
.budget-tools{gap:10px}
#only-rising[aria-pressed=true]{border-color:var(--brand)}
.budget-list .product{width:23%}
.budget-list .status{width:14%}
.budget-list .measure{width:13%}
.budget-list .change{width:15%}
.spend-delta,.explain{display:block}
.spend-delta.rising{color:var(--danger)}
.drop{color:var(--warning)}
.cause{margin-left:5px}
.cause,.description .badge{font-size:11.5px;padding:2px 6px}
.explain{margin:4px 0 0}
.pages{padding:8px 14px;background:var(--subtle);border-radius:0 0 12px 12px}
.pages :deep(nav){margin:0;padding:0}
.batch{position:sticky;bottom:14px;z-index:9;background:var(--text);color:var(--surface);padding:9px 14px;
 margin:0 auto;max-width:100%;box-shadow:var(--pop);border-radius:13px}
.batch button:not(.primary){background:transparent;color:inherit;border-color:color-mix(in srgb,currentColor 35%,transparent)}
@media(max-width:1200px){.order{display:none}.status{width:13%}}
@media(max-width:920px){
  .budget-list{max-height:none;overflow:visible}
  .budget-list table{display:block;min-width:0}
  .budget-list thead,.budget-list tbody{display:block}
  .budget-list thead tr{display:flex;background:var(--subtle)}
  .budget-list thead th{display:none}
  .budget-list thead th.check:has(input){display:flex;width:auto;align-items:center;gap:5px;padding:6px 10px}
  .budget-list thead th.check:has(input)::after{content:'勾选本页'}
  .budget-list tbody tr{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;
    border-top:1px solid var(--line);padding:9px 12px;gap:8px 0}
  .budget-list tbody td{padding:0;border:none;min-width:0;text-align:left;width:auto}
  .budget-list tbody td.check{grid-area:1/1;align-self:start;padding:4px 6px 0 0}
  .budget-list tbody td:nth-child(2){grid-area:1/2;overflow:hidden}
  .budget-list tbody td:last-child{grid-area:1/3;display:flex;flex-direction:column;align-items:end;gap:2px;padding-left:6px}
  .budget-list tbody td.description{grid-area:2/1/3/4}
  .budget-list tbody td.change{grid-area:3/1/4/3;width:auto}
  .budget-list tbody td.measure{grid-area:3/3;text-align:right;width:auto}
  .budget-list td.change small{margin-right:5px}
  .spend-delta{display:inline}
  .budget-list .member{background:var(--subtle)}
  .budget-list tbody tr:hover{background:var(--subtle)}
}
@media(max-width:700px){
  input[type=search]{margin:0;width:100%}
  .controls{padding:10px;gap:8px}
  .controls>.toolbar{gap:6px}
  .controls .slide-track{font-size:12px}
  .controls .slide-track :deep(button){padding-inline:6px}
  .pages{padding:8px}
  .pages :deep(nav){gap:5px}
}
@media(max-width:440px){
  .center{gap:10px}
  .budget-tools .slide-track>button{font-size:11.5px;padding-inline:5px}
  .budget-list tbody tr{padding:10px}
  .budget-list tbody td.change{padding-right:4px}
  .budget-list .cause{font-size:11px}
  .budget-list .reason{display:none}
}
</style>
