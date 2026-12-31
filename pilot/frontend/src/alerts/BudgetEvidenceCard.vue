<script setup lang="ts">
import {computed,ref} from 'vue'
import {can,hasMenu} from '../api'
import {useAlerts} from './store'
import {causeTone,direction,money,budgetShift,observedTime,type BudgetEvidence} from './budget'

const props=defineProps<{evidence:BudgetEvidence;canVisit:boolean}>()
defineEmits<{visit:[]}>()
const alerts=useAlerts()
const points=computed(()=>[
  {label:'前次观测',point:props.evidence.prev,latest:false},
  {label:'最新观测',point:props.evidence.curr,latest:true},
])
const expanded=ref(false)
const canView=computed(()=>can('ads:read')&&props.evidence.changes_restricted===false)
const entries=computed(()=>canView.value?props.evidence.mid_changes??[]:[])
const shortlist=computed(()=>entries.value.filter((row,i)=>i<3||row.in_gap))
const hidden=computed(()=>entries.value.length-shortlist.value.length)
</script>

<template>
  <section class="budget-evidence" :data-cause="evidence.cause_type" aria-label="预算变化依据">
    <div class="verdict-box" :class="causeTone[evidence.cause_type]">
      <h3>{{evidence.verdict_title}}</h3>
      <p>{{evidence.verdict_body}}</p>
      <div class="next"><strong>先核对</strong><span>{{evidence.next_step}}</span></div>
    </div>
    <div v-if="evidence.prev||evidence.curr" class="obs-grid">
      <template v-for="{label,point,latest} in points" :key="label">
        <span v-if="latest" aria-hidden="true" class="arrow">→</span>
        <article class="obs-card" :class="{latest}">
          <div class="obs-top">
            <span>{{label}}</span>
            <time v-if="point" :datetime="point.at" :title="observedTime(point.at)">{{observedTime(point.at)}}</time>
          </div>
          <template v-if="point">
            <strong class="ratio" :class="latest?causeTone[evidence.cause_type]:''">{{point.ratio||'—'}}</strong>
            <div class="amount">
              <span>累计花费 <b>{{money(point.spend)}}</b></span>
              <small v-if="latest&&direction(evidence.spend_delta)!==null"
                     :class="{danger:direction(evidence.spend_delta)===1}">
                {{direction(evidence.spend_delta)===0?'增量 $0.00':money(evidence.spend_delta,true)}}
              </small>
            </div>
            <div class="amount">
              <span>日预算 <b>{{money(point.budget)}}</b></span>
              <small v-if="latest" :class="{warning:direction(evidence.budget_delta)===-1}">
                {{budgetShift(evidence.budget_delta)}}
              </small>
            </div>
          </template>
          <p v-else class="muted">暂无可对比记录</p>
        </article>
      </template>
    </div>
    <section v-if="canView" class="changes">
      <div class="panel-head">
        <h3>当日相关变动与生效核验</h3>
        <button v-if="canVisit" class="btn sm ghost" type="button" @click="$emit('visit')">查看操作时间轴 ›</button>
      </div>
      <ul v-if="entries.length" class="mid-log" id="budget-changes">
        <li v-for="(row,i) in expanded?entries:shortlist" :key="row.at+'-'+i"
            class="mid-item" :class="{highlight:row.in_gap}">
          <div class="change-line">
            <span class="badge" :class="{info:row.source_label==='网页手动'}">{{row.source_label}}</span>
            <span class="badge">{{row.action}}</span>
            <span v-if="row.in_gap" class="between">两次观测间</span>
            <time :datetime="row.at">{{observedTime(row.at)}}</time>
          </div>
          <div class="change-value">{{row.before||'—'}} <span aria-hidden="true">→</span> <b>{{row.after||'—'}}</b></div>
          <p class="verify-strip" :class="row.verify_status">{{row.verify_text}}</p>
        </li>
      </ul>
      <p v-else class="muted">当日未见预算或启停变动记录。</p>
      <button v-if="hidden" class="btn sm ghost show-all" type="button" aria-controls="budget-changes"
              :aria-expanded="expanded" @click="expanded=!expanded">{{expanded?'收起其他变动':'另有 '+hidden+' 条变动，展开查看'}}</button>
      <div v-if="evidence.schedule_note" class="schedule-note">
        <p>{{evidence.schedule_note}}</p>
        <a v-if="alerts.admin&&can('audit:read')&&hasMenu('/admin/audit')" class="btn sm ghost" href="/admin/audit#alert-rules">去登记分时 ›</a>
      </div>
    </section>
    <p v-else class="muted">当前权限仅可核对花费与预算，无法查看活动变动明细。</p>
  </section>
</template>

<style scoped>
.budget-evidence{display:grid;grid-template-columns:minmax(0,1fr);gap:12px;font-size:12.5px;color:var(--secondary)}
.verdict-box,.obs-card,.changes{border-radius:10px;border:1px solid var(--line);padding:12px 14px}
.verdict-box{--tone:var(--secondary);--shade:var(--subtle);background:var(--shade);
  border-color:color-mix(in srgb,var(--tone) 25%,var(--line))}
.verdict-box.danger{--tone:var(--danger);--shade:var(--danger-tint)}
.verdict-box.warning{--tone:var(--warning);--shade:var(--warning-tint)}
.verdict-box.info{--tone:var(--info);--shade:var(--info-tint)}
.verdict-box h3{color:var(--tone);margin-bottom:4px}
.next{border-top:1px solid color-mix(in srgb,var(--tone) 18%,transparent);display:flex;gap:9px;
  margin-top:8px;padding-top:7px;font-size:12px;color:var(--text)}
.next strong{flex:none;color:var(--tone)}
.obs-grid{display:grid;grid-template-columns:minmax(0,1fr) 20px minmax(0,1fr);align-items:stretch;gap:6px}
.obs-card{font-size:12px;padding:10px 12px}
.obs-card.latest{border-color:color-mix(in srgb,var(--brand) 45%,var(--line));background:color-mix(in srgb,var(--tint) 40%,var(--surface))}
.arrow{place-self:center;color:var(--muted);font-size:16px}
.obs-top,.amount,.change-line{display:flex;align-items:center;gap:2px 6px;flex-wrap:wrap}
.obs-top,.amount{justify-content:space-between}
.obs-top,time,.amount small{color:var(--muted);font-size:11.5px}
.ratio{display:block;color:var(--text);font-size:20px;line-height:1.4;margin:4px 0}
.amount b{color:var(--text)}
.amount small.danger,.ratio.danger{color:var(--danger);font-weight:650}
.amount small.warning,.ratio.warning,.between,.warn{color:var(--warning);font-weight:650}
.changes .panel-head{margin:0 0 8px;gap:4px}
.changes h3{font-size:13px}
.mid-log{margin:0;padding:0;list-style:none;display:grid;gap:7px}
.mid-item{background:var(--subtle);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
.mid-item.highlight{border-color:color-mix(in srgb,var(--warning) 48%,var(--line))}
.change-line{gap:5px;font-size:11.5px}
.change-line .badge{padding:1px 6px;font-size:11.5px}
.change-line time{margin-left:auto}
.change-value{margin-block:4px}
.change-value b{color:var(--accent)}
.verify-strip{border-top:1px dashed var(--line);padding-top:5px;font-size:12px}
.ok{color:var(--success)}
.show-all{margin-top:5px}
.schedule-note{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:12px;
 margin-top:9px;border-top:1px solid var(--line);padding-top:8px}
.schedule-note a{flex:none}
@media(max-width:520px){
  .obs-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}
  .arrow{display:none}
  .obs-card{padding:8px}.obs-top{align-items:start;flex-direction:column}
  .obs-top time{font-size:11px}
  .amount{gap:0 4px}
  .verdict-box,.changes{padding:10px}
  .changes .btn{padding-inline:0}
  .change-line time{margin-left:0}
}
</style>
