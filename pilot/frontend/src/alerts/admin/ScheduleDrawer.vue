<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { api } from '../../api'
import { toast } from '../../motion'
import { useAlerts } from '../store'
import DrawerSurface from '../../components/DrawerSurface.vue'
import Icon from '../../components/Icon.vue'
import StateFeedback from '../../components/StateFeedback.vue'
import SegmentedControl from '../../components/SegmentedControl.vue'
import UnsavedPrompt from '../../products/UnsavedPrompt.vue'
import { useEditGuard } from '../../products/useEditGuard'
import Pager from '../../rbac/Pager.vue'
import { mutation,read } from '../../rbac/model'
import TimeGrid from './TimeGrid.vue'
import { root } from './rules'
import { action, apply, fields, historyPoints, readable, span, type Plan, type PlanSummary,
  type Selection, type Interval, type HistoryPoint, type Mode, type Preview } from './intervals'

const props=defineProps<{summary:PlanSummary}>()
const emit=defineEmits<{close:[saved:boolean];editing:[value:boolean]}>()
const alerts=useAlerts()
const endpoint=root+'templates/'+encodeURIComponent(props.summary.plan_key)
const panel=ref<InstanceType<typeof DrawerSurface>>()
const grid=ref<InstanceType<typeof TimeGrid>>()
const head=ref<HTMLFormElement>()
const previewArea=ref<HTMLElement>()
const editing=ref<HTMLElement>()
const {data,loading,problem,denied,reload}=read<Plan>(()=>endpoint)
const {busy,locked,issue,save}=mutation()
const status=ref<'preview'|'save'>()
const mode=ref<Mode>('week')
const selectedDate=ref('')
const first=ref('')
const end=ref('')
const forever=ref(true)
const rows=ref<Interval[]>([])
const previous=ref<Interval[]>()
const selected=ref<Selection>()
const setting=ref<Interval['action']>('fixed')
const amount=ref<number|''>('')
const limit=ref<number|''>('')
const saved=ref(false)
const baseline=ref<number|''>('')
const confirmed=ref(false)
const baseChanged=computed(()=>!!data.value?.manual &&
  String(baseline.value)!==String(data.value.bindings[0]?.baseline??''))
const unconfirmed=computed(()=>!!data.value?.manual && (!confirmed.value || !baseline.value || baseline.value<0.01))
const preview=ref<Preview>()
const logs=ref<HistoryPoint[]>([])
const histories=computed(()=>historyPoints(data.value?.history??[]))
const exceptions=computed(()=>[...new Set(rows.value.map(r=>r.date).filter((d):d is string=>!!d))].sort())
const planType=computed(()=>data.value?.field??props.summary.field)
const readonly=computed(()=>busy.value||locked.value)
const previewPage=ref(1)
const rangePage=ref(1)
const bindingPage=ref(1)
const visibleRanges=computed(()=>rows.value.slice((rangePage.value-1)*8,rangePage.value*8))
const visibleChecks=computed(()=>preview.value?.items.slice((previewPage.value-1)*10,previewPage.value*10))
const visibleBindings=computed(()=>data.value?.bindings.slice((bindingPage.value-1)*10,bindingPage.value*10))
const titles=computed(()=>new Map((data.value?.bindings??[]).map(g=>[g.campaign_id,g.campaign_name])))
const sortKeys=['week','day','date'] as const
const modeOptions=sortKeys.map((value,i)=>({value,label:['按周','按天（每天相同）','指定日期'][i]}))
const validDay=computed(()=>selectedDate.value&&selectedDate.value>=first.value&&
  (forever.value||selectedDate.value<=end.value))
const badDate=computed(()=>exceptions.value.find(date=>date<first.value||(!forever.value&&date>end.value)))
const body=computed(()=>({
  ...(data.value?.manual?{registration:{baseline:baseline.value===''?null:baseline.value,confirmed:confirmed.value}}:{}),
  revision:data.value?.revision,start_date:first.value,end_date:forever.value?null:end.value,intervals:rows.value,
}))
const dirty=computed(()=>!!data.value&&!saved.value&&(baseChanged.value||first.value!==data.value.start_date||
  body.value.end_date!==data.value.end_date||JSON.stringify(rows.value)!==JSON.stringify(data.value.intervals)))
const {asking,guard,discard,keep}=useEditGuard(()=>dirty.value||!!selected.value,()=>busy.value)
const actionNames={fixed:'核对日预算',pause:'核对暂停',enable:'核对开启',percent:'竞价预演',base:'核对恢复'}
function dismiss(){guard(()=>panel.value?.close())}
function cancel(){
  selected.value=undefined
  logs.value=[]
  amount.value=limit.value=''
  grid.value?.clear()
}
function select(value:Selection,changes:HistoryPoint[]){
  if(readonly.value)return
  selected.value=value
  logs.value=changes
  setting.value=planType.value==='bid'?'percent':planType.value==='state'?'pause':'fixed'
  const match=rows.value.find(row=>row.date===value.date&&(value.date||Boolean(row.mask&value.mask))
    &&row.start<=value.start&&row.end>=value.end&&row.action!=='base')
  if(match)setting.value=match.action
  amount.value=match?.value??''
  limit.value=match?.cap??''
  void nextTick(()=>editing.value?.scrollIntoView({block:'nearest'}))
}
function replace(next:Interval[]){
  previous.value=rows.value
  rows.value=next
  cancel()
}
function undo(){
  if(previous.value)rows.value=previous.value
  previous.value=undefined
  cancel()
}
function clear(){
  replace(rows.value.filter(row=>mode.value==='date'?row.date!==selectedDate.value:!!row.date))
}
function update(clearRange=false){
  if(!selected.value||readonly.value)return
  const row:Interval={...selected.value,action:clearRange?'base':setting.value}
  if(row.action==='fixed'||row.action==='percent'){
    if(amount.value==='')return
    row.value=amount.value
    if(row.action==='percent'&&limit.value!=='')row.cap=limit.value
  }
  replace(apply(rows.value,row))
}
function dateMode(day:string){
  mode.value='date'
  selectedDate.value=day
}
function submit(kind:'preview'|'save'){
  if(!data.value||readonly.value||selected.value||!head.value?.reportValidity())return
  if(kind==='save'&&unconfirmed.value)return
  if(badDate.value||(!forever.value&&end.value<first.value)||rows.value.length>512)return
  status.value=kind
  const send=JSON.stringify(body.value)
  if(kind==='preview'){
    preview.value=undefined
    void save(signal=>api<Preview>(endpoint+'/preview',{method:'POST',body:send,signal}),result=>{
      previewPage.value=1
      preview.value=result
      void nextTick(()=>previewArea.value?.scrollIntoView({block:'nearest'}))
    })
  }else if(dirty.value&&planType.value!=='bid'){
    void save(signal=>api<Plan>(endpoint,{method:'PUT',body:send,signal}),confirmed=>{
      saved.value=true
      toast('已保存「'+confirmed.name+'」的核对时段')
      panel.value?.close()
    })
  }
}
watch([selectedDate,mode],cancel)
watch(rows,()=>{rangePage.value=1})
watch(body,()=>{preview.value=undefined})
watch(data,value=>{
  if(!value)return
  baseline.value=value.bindings[0]?.baseline!=null?Number(value.bindings[0].baseline):''
  confirmed.value=false
  first.value=value.start_date
  end.value=value.end_date||''
  forever.value=!value.end_date
  selectedDate.value=alerts.summary?.today||first.value
  if(!validDay.value)selectedDate.value=first.value
  rows.value=value.intervals
})
emit('editing',true)
</script>

<template>
  <DrawerSurface ref="panel" title-id="schedule-title" wide @dismiss="dismiss" @closed="emit('close',saved)">
    <div class="sheet">
      <header class="panel-head">
        <div>
          <div class="toolbar">
            <span class="badge warning">仅用于核对提醒，不会修改领星配置</span>
            <span class="badge info">美西时间 · 自动适配夏冬令时</span>
          </div>
          <h2 id="schedule-title">{{fields[planType]}} · {{summary.name}}</h2>
        </div>
        <button type="button" class="btn sm ghost" aria-label="关闭" :disabled="busy" @click="dismiss">
          <Icon name="x"/>
        </button>
      </header>
      <div class="body">
        <StateFeedback v-if="loading" state="loading"/>
        <StateFeedback v-else-if="problem" :state="denied?'forbidden':'error'" :message="problem" @retry="reload"/>
        <fieldset v-else-if="data" :disabled="readonly" class="stack editor">
          <div class="pair">
            <form ref="head" class="box" @submit.prevent>
              <div class="panel-head">
                <strong>生效日期</strong>
                <label><input type="checkbox" v-model="forever"/>长期有效</label>
              </div>
              <div class="choices">
                <input type="date" required v-model="first" aria-label="生效日期"/>
                <span>至</span>
                <input type="date" :disabled="forever" :required="!forever" :min="first"
                   v-model="end" aria-label="结束日期"/>
              </div>
            </form>
            <div class="box">
              <strong>未设置时段如何核对？</strong>
              <p class="muted">{{planType==='bid'?'竞价只作公式预演，原价不明时不推算。':
                '按每个活动自己的基础'+(planType==='budget'?'预算':'状态')+'核对是否按时恢复，原设置不明时等待同步。'}}</p>
            </div>
          </div>
          <div v-if="data.manual" class="box stack">
            <strong>按活动登记 · {{data.bindings[0]?.campaign_name}}</strong>
            <p class="muted">领星未提供模板名称。历史操作仅供核对，不会自动填成规则。请按领星当前设置填写，保存后只核查未来时段。</p>
            <div class="toolbar">
              <label>基础日预算（美元）
                <input v-model.number="baseline" type="number" min="0.01" max="1000000" step="0.01"
                       placeholder="填写原预算" aria-label="基础日预算"/>
              </label>
              <label><input type="checkbox" v-model="confirmed"/> 已对照领星确认该活动的原预算、时段及回调设置</label>
            </div>
          </div>
          <details v-else class="box">
            <summary>关联 {{data.bound}} 个活动 · 查看各自的原设置</summary>
            <div v-for="item in visibleBindings" :key="item.campaign_id" class="line">
              <span>{{item.campaign_name}}</span>
              <small class="muted">{{item.observed_day}} · {{item.baseline!=null&&planType!=='state'?'$':''}}{{readable(item.baseline)}}</small>
            </div>
            <Pager v-if="data.bindings.length>10" :page="bindingPage" :total="data.bindings.length" :size="10" @page="bindingPage=$event"/>
          </details>
          <div class="panel-head">
            <SegmentedControl label="分时设置方式" v-model="mode" :options="modeOptions"/>
            <div class="toolbar">
              <button type="button" class="btn ghost sm" v-if="previous" @click="undo">撤销上一步</button>
              <button type="button" class="btn sm" :disabled="mode==='date'?!exceptions.includes(selectedDate):!rows.some(r=>!r.date)"
                @click="clear">{{mode==='date'?'恢复每周设置':'清空每周时段'}}</button>
            </div>
          </div>
          <div v-if="mode==='date'||exceptions.length" class="toolbar">
            <label v-if="mode==='date'" class="toolbar">指定日期
              <input type="date" v-model="selectedDate" :min="first" :max="forever?undefined:end"/>
            </label>
            <select v-if="exceptions.length" aria-label="已单独设置的日期" :value="mode==='date'?selectedDate:''"
                @change="dateMode(($event.target as HTMLSelectElement).value)">
              <option value="" disabled>已单独设置 {{exceptions.length}} 天</option>
              <option v-for="date in exceptions" :key="date">{{date}}</option>
            </select>
            <span class="muted">指定日期单独生效，不会随每周设置改变。</span>
          </div>
          <p v-if="mode==='date'&&!validDay" class="notice warning">请选择生效范围内的日期。</p>
          <template v-else>
            <p class="muted">拖拽选择连续时段，也可按住 Shift 加方向键扩选。虚线格可查看历史操作，只作参考。</p>
            <TimeGrid ref="grid" :rows="rows" :history="histories" :mode="mode" :date="selectedDate"
               :disabled="readonly" @select="select" @cancel="cancel"/>
          </template>
          <form v-if="selected" ref="editing" class="box stack edit" @submit.prevent="update()">
            <div class="panel-head">
              <strong>已选 {{span(selected)}}</strong>
              <button type="button" class="btn sm ghost" @click="update(true)">清空该时段</button>
            </div>
            <div class="toolbar choices">
              <label class="field">调整方式
                <select v-model="setting" data-action-type>
                  <option v-if="planType==='budget'" value="fixed">设为固定日预算</option>
                  <template v-else-if="planType==='state'">
                    <option value="pause">暂停投放</option><option value="enable">开启投放</option>
                  </template>
                  <option v-else value="percent">按比例调价（仅预演）</option>
                </select>
              </label>
              <label v-if="setting==='fixed'||setting==='percent'" class="field">
                {{setting==='fixed'?'目标日预算（美元）':'调整比例（% · 降低填负数）'}}
                <input type="number" v-model.number="amount" data-slot-amount required :min="setting==='fixed'?0.01:-100" max="1000000" step=".01"/>
              </label>
              <label v-if="setting==='percent'" class="field">最高不超过（美元，可选）
                <input type="number" v-model.number="limit" min=".01" max="1000000" step=".01"/>
              </label>
              <button type="submit" class="btn sm primary">确定</button>
              <button type="button" class="btn sm" @click="cancel">取消</button>
            </div>
            <p v-if="selected.end-selected.start<=60" class="muted">时段较短，期间数据不足时暂不报异常，结束后仍核对恢复情况。</p>
            <div v-if="logs.length" class="history">
              <div v-for="(log,i) in logs" :key="i">{{log.day}} {{log.time}} · {{log.text}}</div>
            </div>
          </form>
          <section class="box">
            <h3>已设时段 · 美西时间</h3>
            <p class="muted">开始时核对是否生效，结束时核对下一时段或是否恢复原设置。相同时段连续衔接时不重复提醒。</p>
            <p v-if="!rows.length" class="muted">暂未设置特殊时段。</p>
            <div v-for="(item,i) in visibleRanges" :key="i" class="line">
              <strong>{{span(item)}}</strong><span>{{action(item)}}</span>
            </div>
            <Pager v-if="rows.length>8" :page="rangePage" :size="8" :total="rows.length" @page="rangePage=$event"/>
          </section>
          <div v-if="preview" ref="previewArea" class="box">
            <h3>下周预演 · 共 {{preview.total}} 次{{preview.total>preview.items.length?'，显示前 '+preview.items.length+' 次':''}}</h3>
            <p v-if="!preview.total" class="muted">下周没有可核对的变更，请检查生效日期、活动和时段。</p>
            <div v-for="(item,i) in visibleChecks" :key="i" class="line">
              <span>{{item.day}} {{item.at}} · {{titles.get(item.campaign_id)||item.campaign_id}}</span>
              <span :class="{warn:item.uncertain}">{{actionNames[item.action]}} · {{readable(item.expected)}}
                {{!item.at_utc?'（该时刻待核对）':''}}</span>
            </div>
            <Pager v-if="preview.items.length>10" :page="previewPage" :size="10" :total="preview.items.length" @page="previewPage=$event"/>
          </div>
        </fieldset>
      </div>
      <footer>
        <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
        <template v-else>
          <div class="muted">
            <span v-if="issue" class="warn" role="alert">{{issue}}{{locked?' 请重新打开并核对。':''}}</span>
            <span v-else-if="badDate" class="warn">{{badDate}} 的单独设置超出生效日期。</span>
            <span v-else-if="rows.length>512" class="warn">时段过多，请合并后再保存。</span>
            <span v-else>{{selected?'请先确认或取消选中的时段。':planType==='bid'?'仅作公式预演，不会启用提醒。':'取消不会影响已保存的时段。'}}</span>
          </div>
          <div class="toolbar">
            <button type="button" class="btn sm" :disabled="busy" @click="dismiss">取消</button>
            <button v-if="data" type="button" class="btn sm" :disabled="readonly||!!selected||!!badDate||rows.length>512"
              @click="submit('preview')">{{busy&&status==='preview'?'正在预演…':'预演下周'}}</button>
            <button v-if="data&&planType!=='bid'" type="button" class="btn sm primary"
              :disabled="readonly||!!selected||!!badDate||rows.length>512||!dirty||unconfirmed" @click="submit('save')">
              {{busy&&status==='save'?'正在保存…':'保存时段'}}
            </button>
          </div>
        </template>
      </footer>
    </div>
  </DrawerSurface>
</template>
<style scoped>
.sheet{display:flex;flex-direction:column;height:100%;overflow-wrap:anywhere}
header,footer{padding:14px 20px;background:var(--surface);flex:none}
header{border-bottom:1px solid var(--line)}
header>div{flex:1;min-width:0}h2{margin-top:6px}
.sheet .panel-head{margin-bottom:0}
.body{padding:16px 20px;overflow:auto;overscroll-behavior:contain;flex:1}
.editor{margin:0;padding:0;border:0;gap:12px}
.box{border:1px solid var(--line);border-radius:10px;background:var(--surface);padding:12px 14px}
.box p,.choices{margin-top:6px}
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.choices,.line,footer{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.choices input[type=date]{flex:1 1 100px}
.line,footer{justify-content:space-between;border-top:1px solid var(--line)}
.line{font-size:12px;margin-top:8px;padding-top:8px}
.edit{border-color:var(--brand);gap:8px;animation:surface-in var(--fast)}
.edit .choices{align-items:flex-end}.edit input{width:100%}
.history{font-size:12px;max-height:112px;overflow:auto}
summary{cursor:pointer;color:var(--accent);font-weight:600}
.warn{color:var(--warning)}
@media(max-width:800px){.pair{grid-template-columns:1fr}.body{padding:12px}}
</style>
