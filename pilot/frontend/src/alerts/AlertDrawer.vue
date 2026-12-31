<script setup lang="ts">
import { ref,shallowRef,watch } from 'vue'
import { api,ApiError,can } from '../api'
import { canReview,reviewSelection } from '../termsReview/review'
import DrawerSurface from '../components/DrawerSurface.vue'
import StateFeedback from '../components/StateFeedback.vue'
import Icon from '../components/Icon.vue'
import { useOps } from '../ops/context'
import { act,operation } from './actions'
import { endpoint,categories,levels,stamp,statuses,tones,type Detail } from './model'
import AlertTrend from './AlertTrend.vue'
import BudgetEvidenceCard from './BudgetEvidenceCard.vue'
import { causeLabel,causeTone } from './budget'
import GroupMembers from './GroupMembers.vue'
import { incidentOverlay,dismissIncident,sceneTarget } from './overlay'
import { useAlerts } from './store'
const props=defineProps<{id:string}>()
const ops=useOps()
const alerts=useAlerts()
const panel=ref<InstanceType<typeof DrawerSurface>>()
const item=shallowRef<Detail>()
const chosen=ref('')
const problem=ref('')
const pending=ref(false)
const refresh=ref(0)
let destination:ReturnType<typeof sceneTarget>
watch(()=>[props.id,alerts.changed,refresh.value,incidentOverlay.members] as const,async([id,,,members],_,cleanup)=>{
  if(members){item.value=undefined;return}
  const task=new AbortController()
  cleanup(()=>task.abort())
  if(item.value?.public_id!==id)item.value=undefined
  pending.value=true
  chosen.value=''
  problem.value=''
  try{
    const value=await api<Detail>(endpoint+'incidents/'+id,{signal:task.signal})
    if(task.signal.aborted)return
    if(value.public_id!==id||!value.scene||!Array.isArray(value.groups))throw new Error()
    item.value=value
  }catch(e){
    if(task.signal.aborted)return
    item.value=undefined
    problem.value=e instanceof ApiError&&[403,404].includes(e.status)?
      '这条提醒已不在当前可查看的范围内。':'暂时无法读取详情，请重试。'
  }finally{if(!task.signal.aborted)pending.value=false}
},{immediate:true})
function openReview(){
  if(!item.value||!can('terms:read')||!canReview(item.value))return
  destination={view:'terms',selection:{...reviewSelection(item.value),fromIncident:item.value.public_id}}
  panel.value?.close()
}
function visit(){
  if(!item.value)return
  destination=sceneTarget(item.value,chosen.value)
  if(destination)panel.value?.close()
}
function closed(){
  if(destination&&alerts.read){
    incidentOverlay.id=''
    incidentOverlay.members=''
    ops.navigate(destination.view,destination.selection)
  } else dismissIncident()
}
</script>

<template>
  <DrawerSurface ref="panel" title-id="alert-heading" @dismiss="panel?.close()" @closed="closed">
    <div v-if="incidentOverlay.members" class="alert-detail">
      <header class="panel-head">
        <h2 id="alert-heading">分时提醒 · 受影响的广告活动</h2>
        <button type="button" class="btn sm ghost" aria-label="关闭" @click="panel?.close()"><Icon name="x"/></button>
      </header>
      <GroupMembers :source="incidentOverlay.members" />
    </div>
    <div v-else class="alert-detail" :class="{'budget-detail':!!item?.budget_evidence}">
      <header class="panel-head">
        <div>
          <div class="toolbar" v-if="item">
            <span class="badge" :class="tones[item.severity]">{{levels[item.severity]}}</span>
            <span class="badge">{{item.budget_evidence?'预算消耗':categories[item.category]}}</span>
            <span v-if="item.budget_evidence" class="badge" :class="causeTone[item.budget_evidence.cause_type]">
              {{causeLabel[item.budget_evidence.cause_type]}}
            </span>
            <span class="badge" v-if="item.severity!=='OPP'">{{statuses[item.status]}}</span>
          </div>
          <h2 id="alert-heading">{{item?item.product+' · '+item.object:'预警详情'}}</h2>
          <p v-if="item" class="muted">{{item.parents.join(' · ')}}</p>
        </div>
        <button type="button" class="btn sm ghost" aria-label="关闭" @click="panel?.close()"><Icon name="x"/></button>
      </header>
      <StateFeedback v-if="problem" state="error" :message="problem" @retry="refresh++"/>
      <StateFeedback v-else-if="!item" state="loading"/>
      <template v-else>
        <div class="body stack" :aria-busy="pending">
          <BudgetEvidenceCard v-if="item.budget_evidence" :key="item.public_id" :evidence="item.budget_evidence"
             :can-visit="!!sceneTarget(item,chosen)&&!pending&&!operation.pending" @visit="visit"/>
          <div v-else class="conclusion">
            <h3>{{item.title}}</h3>
            <p>{{item.reason}}</p>
            <div class="toolbar">
              <span>当前　<strong>{{item.actual}}</strong></span>
              <span>参考　{{item.standard}}</span>
              <span>最近更新　{{stamp(item.updated_at)}}</span>
            </div>
          </div>
          <button v-if="can('terms:read')&&canReview(item)" type="button" data-review-alert class="btn sm"
            :disabled="pending||operation.pending" @click="openReview">查看近 30 天</button>
          <AlertTrend :points="item.trend" :focus="item.day" :key="item.public_id"/>
          <details>
            <summary>处理记录（{{item.events.length===60?'最近 ':''}}{{item.events.length}} 条）</summary>
            <p v-for="(event,i) in item.events" :key="i"><b>{{stamp(event.at)}}</b>　{{event.text}}</p>
          </details>
          <label class="field" v-if="!item.budget_evidence&&item.groups.length>1&&!item.scene.group_id&&(item.scene.ad_type||'SP')==='SP'">
            选择要查看的广告组
            <select v-model="chosen" aria-label="选择要查看的广告组">
              <option value="">只定位广告活动</option>
              <option v-for="group in item.groups" :key="group.id" :value="group.id">{{group.name}} · {{group.id}}</option>
            </select>
          </label>
        </div>
        <footer class="toolbar">
          <template v-if="alerts.handle&&item.severity!=='OPP'&&(item.status==='pending'||item.status==='followup'||item.status==='snoozed')">
            <button class="btn sm primary" :disabled="pending||operation.pending" @click="act('resolved',[item])">标记已处理</button>
            <button v-if="item.status==='pending'" class="btn sm" :disabled="pending||operation.pending" @click="act('followup',[item])">明天复查</button>
            <button v-if="item.status!=='snoozed'" class="btn sm" :disabled="pending||operation.pending" @click="act('snoozed',[item])">7 天内不再提醒</button>
          </template>
          <span v-if="item.status==='revoked'" class="muted">订单已补入，系统已自动撤销</span>
          <button v-if="sceneTarget(item,chosen)" class="btn sm ghost visit" :disabled="pending||operation.pending" @click="visit">去现场查看 ›</button>
          <span v-else-if="!item.budget_evidence?.changes_restricted" class="muted">当前范围内无法定位原记录</span>
        </footer>
      </template>
    </div>
  </DrawerSurface>
</template>

<style scoped>
:global(.drawer-layer:has(.alert-detail)){--width:min(510px,calc(100vw - 16px))!important}
:global(.drawer-layer:has(.budget-detail)){--width:min(574px,calc(100vw - 16px))!important}
:global(dialog.motion-drawer:has(.alert-detail)){padding:0;overflow:hidden}
.alert-detail{display:flex;flex-direction:column;height:100%;overflow-wrap:anywhere}
header.panel-head,footer{background:var(--subtle);padding:15px 18px;gap:7px;margin:0}
header.panel-head{align-items:start;flex-wrap:nowrap;border-bottom:1px solid var(--line)}
header>div{min-width:0;max-height:24dvh;overflow:auto}
header button{flex:none}
footer{border-top:1px solid var(--line);padding-block:12px}
.visit{margin-left:auto}
h2{margin-top:6px;font-size:15px}
.body{padding:16px 18px;overflow-y:auto;flex:1;overscroll-behavior:contain}
.conclusion,details{border:1px solid var(--line);border-radius:10px;padding:13px}
.conclusion{background:var(--subtle);color:var(--secondary)}
.conclusion p{margin-top:5px}
.conclusion .toolbar{font-size:12px;padding-top:9px;border-top:1px solid var(--line);margin-top:9px}
details{font-size:12px}
details p{margin-top:6px}
summary{cursor:pointer;font-weight:600}
strong{color:var(--text)}
.budget-detail .body{gap:12px}
@media(max-width:550px){
  .budget-detail .body{padding:10px 11px}
  .budget-detail footer,.budget-detail header{padding:10px 11px}
  .budget-detail .toolbar{gap:5px}
  .budget-detail footer{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
  .budget-detail .visit{margin:0}
  .budget-detail h2{font-size:14px}
}
</style>
