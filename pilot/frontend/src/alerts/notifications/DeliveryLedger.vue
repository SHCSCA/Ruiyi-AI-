<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { hasMenu } from '../../api'
import Icon from '../../components/Icon.vue'
import StateFeedback from '../../components/StateFeedback.vue'
import { bj, read } from '../../rbac/model'
import { label, root, type Detail, type Job } from './model'

const props=defineProps<{focusId:string}>()
const day=86400000
function date(daysAgo=0){return bj(new Date(Date.now()-daysAgo*day).toISOString()).slice(0,10)}
const from=ref(date(6))
const to=ref(date())
const kind=ref('')
const status=ref('')
const size=ref(20)
const selected=ref(props.focusId)
const history=ref([''])
const rangeIssue=computed(()=>{
  const span=(Date.parse(to.value)-Date.parse(from.value))/day
  if(!Number.isFinite(span))return '请选择完整的开始和结束日期。'
  if(span<0)return '结束日期不能早于开始日期。'
  return span>30?'单次最多查看 31 天，请缩短日期范围。':''
})
watch([from,to,kind,status,size],()=>{
  history.value=['']
  selected.value=''
},{flush:'sync'})
const list=read<{items:Job[];next_cursor:string|null}>(()=>{
  if(rangeIssue.value)return ''
  const q=new URLSearchParams({from:from.value,to:to.value,limit:String(size.value)})
  if(kind.value)q.set('kind',kind.value)
  if(status.value)q.set('status',status.value)
  const cursor=history.value.at(-1)
  if(cursor)q.set('cursor',cursor)
  return root+'ledger?'+q
},180)
const {data,loading,problem,denied}=list
const detail=read<Detail>(()=>selected.value?root+'ledger/'+encodeURIComponent(selected.value):'')
const {data:current,loading:pending,problem:failed}=detail
const href=computed(()=>{
  const id=current.value?.public_id
  return id&&/^[a-f0-9]{32}$/.test(id)&&hasMenu('/workbench-next')?'/workbench-next#alerts/'+id:''
})
function toggle(id:string){selected.value=selected.value===id?'':id}
function more(next:boolean){
  selected.value=''
  if(next&&data.value?.next_cursor)history.value.push(data.value.next_cursor)
  else if(!next&&history.value.length>1)history.value.pop()
}
function refresh(){
  if(history.value.length>1){history.value=[''];selected.value=''}
  else{list.reload();if(selected.value)detail.reload()}
}
function clear(){
  from.value=date(6)
  to.value=date()
  kind.value=status.value=''
  selected.value=''
  if(history.value.length>1)history.value=['']
}
function tone(value:string){
  if(/已提交钉钉|已送达|本人已确认/.test(value))return 'success'
  if(value.includes('失败'))return 'danger'
  if(/待确认|延后|未受理/.test(value))return 'warning'
  if(/等待|正在/.test(value))return 'info'
  return ''
}
const orphan=computed(()=>selected.value&&data.value&&!data.value.items.some(i=>i.id===selected.value))
</script>

<template>
  <section class="panel stack ledger" data-ledger>
    <div class="panel-head">
      <div>
        <h2>发送台账</h2>
        <p>已提交钉钉代表平台已受理，送达情况需另行确认。</p>
      </div>
      <button type="button" class="btn sm" :disabled="loading||!!rangeIssue" @click="refresh">
        <Icon name="refresh" :size="14"/>刷新记录
      </button>
    </div>
    <div class="toolbar filters">
      <label class="field">开始日期<input type="date" v-model="from" required aria-label="开始日期"/></label>
      <label class="field">结束日期<input type="date" v-model="to" required aria-label="结束日期"/></label>
      <label class="field">消息类型
        <select v-model="kind" aria-label="消息类型">
          <option value="">全部类型</option>
          <option value="p0">紧急提醒</option>
          <option value="digest">夜间汇总</option>
          <option value="brief">每日晨报</option>
          <option value="test">测试单聊</option>
        </select>
      </label>
      <label class="field">发送状态
        <select v-model="status" aria-label="发送状态">
          <option value="">全部状态</option>
          <option value="waiting">等待或正在发送</option>
          <option value="accepted">已提交钉钉</option>
          <option value="unknown">发送结果待确认</option>
          <option value="confirmed">本人已确认</option>
          <option value="cancelled">已取消或跳过</option>
          <option value="failed">发送失败</option>
        </select>
      </label>
      <button type="button" class="btn ghost" @click="clear">重置为近 7 天</button>
    </div>
    <p v-if="rangeIssue" role="alert" class="notice warning">{{rangeIssue}}</p>
    <StateFeedback v-else-if="loading" state="loading"/>
    <StateFeedback v-else-if="problem" :state="denied?'forbidden':'error'" title="暂时无法查看发送记录"
      :message="label(problem,'请稍后重试。')" @retry="refresh"/>
    <template v-else-if="data">
      <div v-if="data.items.length||orphan" class="records">
        <div class="grid columns" aria-hidden="true">
          <span>时间</span><span>消息类型</span><span>接收人</span><span>发送状态</span><span>说明</span>
        </div>
        <article v-for="row in (orphan&&current?[current,...data.items]:data.items)" :key="row.id">
          <button class="grid line" type="button" :aria-expanded="selected===row.id"
              @click="toggle(row.id)" data-ledger-row>
            <time>{{bj(row.created_at).slice(5)}}</time>
            <span class="kind">{{label(row.kind,'通知')}}</span>
            <span class="who" :title="label(row.target)">{{label(row.target)}}</span>
            <span class="badge" :class="tone(row.status)">{{label(row.status,'状态待核对')}}</span>
            <span class="reason" :title="label(row.reason||row.summary)">{{label(row.reason||row.summary)}}</span>
            <Icon class="caret" name="down" :size="16"/>
          </button>
          <Transition name="entry">
            <div v-if="selected===row.id" class="details" data-ledger-detail>
              <p v-if="pending" class="muted">正在查看发送记录…</p>
              <div v-else-if="failed" class="toolbar">
                <p role="alert">暂时无法查看详情。</p>
                <button type="button" class="btn sm" @click="detail.reload">重新加载</button>
              </div>
              <template v-else-if="current?.id===row.id">
                <div class="panel-head">
                  <h3>{{label(current.summary,'发送经过')}}</h3>
                  <a v-if="href" :href="href">查看关联异常 ›</a>
                </div>
                <p v-if="current.status.includes('待确认')" class="notice warning">
                  暂时无法确认钉钉是否受理。为避免重复打扰，系统不会自动重发。
                </p>
                <ol v-if="current.events.length">
                  <li v-for="(event,i) in current.events" :key="i" data-ledger-event>
                    <time>{{bj(event.at)}}</time>
                    <span>{{event.attempt?'第 '+event.attempt+' 次尝试':'发送前'}}</span>
                    <b>{{label(event.status,'状态待核对')}}</b>
                    <span>{{label(event.reason)}}</span>
                  </li>
                </ol>
                <p v-else class="muted">尚未产生发送记录。</p>
              </template>
            </div>
          </Transition>
        </article>
        <p v-if="orphan&&!current" class="notice">{{pending?'正在查看这条记录…':'请刷新后核对这条测试记录。'}}</p>
      </div>
      <StateFeedback v-else state="empty" title="这段时间没有符合条件的通知" message="可更改日期或清除筛选后查看。"/>
      <div class="toolbar pager">
        <select v-model.number="size" aria-label="每页条数">
          <option :value="20">每页 20 条</option><option :value="50">每页 50 条</option>
        </select>
        <button type="button" class="btn sm" :disabled="history.length===1" @click="more(false)">上一页</button>
        <span class="muted">第 {{history.length}} 页</span>
        <button type="button" class="btn sm" :disabled="!data.next_cursor" @click="more(true)">下一页</button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.filters{align-items:end}
.filters input,.filters select{width:100%}
.filters input[type=date]{min-width:160px}
.records{border-radius:9px;border:1px solid var(--line);overflow:hidden}
.grid{display:grid;grid-template-columns:112px 104px minmax(74px,1fr) 132px minmax(100px,1.5fr) 16px;
  gap:10px;padding:12px 14px;align-items:center;text-align:left;min-width:0}
.columns{background:var(--subtle);font-size:12px;color:var(--muted)}
.line{width:100%;border:0;border-top:1px solid var(--line);border-radius:0;font-weight:400;line-height:1.6}
.line[aria-expanded=true]{background:var(--tint);color:var(--accent)}
.line .badge{justify-self:start}
time,.reason{color:var(--muted);font-size:12px}
.reason,.who{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.details{padding:16px 18px;background:var(--subtle);overflow-wrap:anywhere}
.panel-head:has(h3){margin-bottom:9px}
ol{padding:0;display:grid;gap:6px;color:var(--secondary);font-size:12px;margin-top:12px}
li{display:grid;grid-template-columns:148px 92px 125px 1fr;gap:8px;border-left:2px solid var(--aqua);padding-left:9px}
.pager{justify-content:flex-end}
.entry-enter-active,.entry-leave-active{transition:opacity var(--fast),translate var(--fast)}
.entry-enter-from,.entry-leave-to{opacity:0;translate:0 -4px}
@media(max-width:1100px){
  .columns{display:none}
  .line{grid-template-columns:minmax(0,1fr) auto 16px;gap:5px 9px}
  .kind{grid-row:1;grid-column:1;font-weight:600}
  .line time{grid-row:2;grid-column:2}
  .line .badge{grid-row:1;grid-column:2}
  .caret{grid-row:1/3;grid-column:3}
  .reason{grid-column:1/-1;white-space:normal;overflow-wrap:anywhere}
  li{grid-template-columns:1fr auto}
}
@media(max-width:420px){
  .filters .field:has(input[type=date]){grid-column:1/-1}
}
@media(max-width:620px){
  .filters{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
  .filters .field{max-width:100%}
  .pager{gap:5px}
  .details{padding:12px}
  .line{padding:10px;gap:4px}
}
</style>
