<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import Icon from '../../components/Icon.vue'
import SegmentedControl from '../../components/SegmentedControl.vue'
import StateFeedback from '../../components/StateFeedback.vue'
import UnsavedPrompt from '../../products/UnsavedPrompt.vue'
import { useEditGuard } from '../../products/useEditGuard'
import { read } from '../../rbac/model'
import { label, modes, root, useChannel, type Confirm, type Routes } from './model'
import MessagePreview from './MessagePreview.vue'

const DeliveryLedger=defineAsyncComponent(()=>import('./DeliveryLedger.vue'))
const CompanyRoutes=defineAsyncComponent(()=>import('./CompanyRoutes.vue'))
const emit=defineEmits<{form:[dirty:boolean,busy:boolean]}>()
const {data,draft,dirty,ready,active,running,state,canEdit,canClose,canTest,wait,clock,receipt,
  loading,unavailable,denied,busy,issue,locked,reset,reload,change,test}=useChannel()
const tab=ref('settings')
const dialog=ref<HTMLDialogElement>()
const confirm=ref<Confirm>()
const routes=ref(false)
const focused=ref('')
const form=ref<HTMLFormElement>()
const company=computed(()=>data.value?.max_mode==='TEAM_DM'||data.value?.max_mode==='GROUP')
const audience=read<Routes>(()=>company.value&&ready.value?root+'routes':'')
watch(()=>data.value?.revision,(n,old)=>{
  if(old!=null&&n!==old&&company.value&&ready.value)audience.reload()
})
const approved=computed(()=>audience.data.value?.items.filter(r=>r.enabled&&r.kind===data.value?.max_mode).length??0)
const eligible=computed(()=>!!draft.value&&(draft.value.p0_enabled||draft.value.brief_enabled)
  &&draft.value.quiet_start!==draft.value.quiet_end)
const canStart=computed(()=>canEdit.value&&eligible.value&&(!company.value||approved.value>0))
const recipient=computed(()=>{
  const c=data.value
  if(!c||c.max_mode==='OFF')return '尚未开放发送'
  return c.max_mode==='SELF'?label(c.self_label,'本人钉钉账号'):modes[c.max_mode]
})
const testLabel=computed(()=>{
  if(!running.value||data.value?.mode!=='SELF')return ''
  if(wait.value)return clock.value+' 后可再测试'
  if(dirty.value)return '请先保存或撤销修改'
  if(data.value.used>=data.value.daily_limit)return '今日额度已用完'
  return canTest.value?'每天最多 2 次':'暂时不能测试，请稍后查看'
})
watch([dirty,busy,routes,confirm],()=>{
  emit('form',dirty.value,busy.value||routes.value||!!confirm.value)
},{immediate:true})
const {asking,guard,discard,keep}=useEditGuard(()=>dirty.value,()=>busy.value)
watch([company,ready],()=>{if(!company.value||!ready.value)routes.value=false})
// Inspect the source change before save() releases its busy flag. A later poll still invalidates an open confirmation.
watch(data,(c,previous)=>{
  if(!c){routes.value=false;confirm.value=undefined;focused.value='';return}
  if(confirm.value&&!busy.value&&previous&&(locked.value||previous.revision!==c.revision||previous.max_mode!==c.max_mode)){
    cancel()
    issue.value='通知设置已变化，请核对后再操作。'
  }
},{flush:'sync'})
function move(to:string,id=''){
  if(tab.value===to)return
  guard(()=>{
    reset()
    focused.value=id
    tab.value=to
  })
}
function cancel(){
  if(busy.value)return
  confirm.value=undefined
  dialog.value?.close()
}
async function ask(action:Confirm){
  if(busy.value||confirm.value)return
  if(action==='start'&&(!canStart.value||!form.value?.reportValidity()))return
  if(action==='test'&&!canTest.value||action==='stop'&&!canClose.value)return
  keep()
  confirm.value=action
  await nextTick()
  dialog.value?.showModal()
}
async function send(){
  if(busy.value||!data.value||!confirm.value)return
  const action=confirm.value
  if(action==='test')await test()
  else await change(action==='stop'?'OFF':data.value.max_mode)
  cancel()
}
function save(){
  if(!active.value||!data.value||!eligible.value||!dirty.value||!canEdit.value)return
  keep()
  void change(data.value.mode)
}
const confirmText={test:'发送测试单聊',start:'开启通知',stop:'关闭通知'}
</script>

<template>
  <div class="stack notifications" data-notifications>
    <StateFeedback v-if="loading" state="loading"/>
    <StateFeedback v-else-if="!data||!draft" :state="denied?'forbidden':'error'"
      :message="denied?'当前账号无权管理通知。':'暂时无法读取通知设置。'" @retry="reload()"/>
    <template v-else>
      <div class="panel-head strip">
        <SegmentedControl :model-value="tab" label="通知管理" :options="[
          {value:'settings',label:'通知通道'},{value:'ledger',label:'发送台账'}
        ]" @update:model-value="move(String($event))"/>
        <span class="muted">以下时间均为北京时间</span>
      </div>
      <UnsavedPrompt v-if="asking" @discard="discard" @keep="keep"/>
      <div class="panel panel-head status" data-channel-state>
        <div class="toolbar">
          <span class="badge" data-effective-mode :class="running?'success':active||!ready?'warning':''">
            <i aria-hidden="true"/>{{state}}
          </span>
          <span v-if="company" class="usage">今日共用 <b>{{data.used}}</b> 次 · 每人上限 {{data.daily_limit}} 次</span>
          <span v-else class="usage">今日已用 <b>{{data.used}}/{{data.daily_limit}}</b></span>
          <span class="muted">{{!data.brief_enabled?'晨报已关闭':(running?'下次晨报 ':'晨报时间 ')+data.brief_time}}</span>
        </div>
        <div class="toolbar">
          <template v-if="running&&data.mode==='SELF'">
            <small class="muted" data-test-wait>{{testLabel}}</small>
            <button type="button" class="btn sm" data-test-send :disabled="!canTest" @click="ask('test')">
              发送测试单聊
            </button>
          </template>
          <button v-if="active" type="button" class="btn sm danger" data-stop :disabled="!canClose" @click="ask('stop')">
            关闭通知
          </button>
        </div>
      </div>
      <div v-if="issue||locked||unavailable||!ready||data.warning" class="notice warning toolbar" role="alert">
        <span>{{unavailable?'暂时无法核实发送状态。':issue?label(issue,'操作未完成，请核对最新记录。'):
          label(data.warning,'发送服务未就绪，恢复后才可开启或测试。')}}</span>
        <button type="button" class="btn sm" :disabled="busy" @click="guard(()=>reload())">重新载入</button>
      </div>
      <div v-if="receipt&&tab==='settings'" class="notice toolbar" role="status" data-test-receipt>
        <span>已申请测试单聊 · 提交时{{label(receipt.status,'等待发送')}}</span>
        <button type="button" class="btn sm ghost" @click="move('ledger',receipt.id)">查看发送记录 ›</button>
      </div>
      <DeliveryLedger v-if="tab==='ledger'" :focus-id="focused"/>
      <form v-else ref="form" class="panel settings" @submit.prevent="save">
        <div class="editor">
          <section>
            <h3>发给谁</h3>
            <div class="recipient">
              <span class="avatar"><Icon :name="company?'workspace':'user'" :size="19"/></span>
              <div>
                <strong>{{recipient}}</strong>
                <p class="muted" v-if="company">
                  {{audience.problem.value?'暂时无法核对接收人。':audience.loading.value?'正在核对接收范围…':
                    approved?'已选用 '+approved+' 个接收对象。':'请先选用接收人。'}}仅发送权限内的提醒。
                </p>
                <p class="muted" v-else-if="data.max_mode==='SELF'">仅本人可接收钉钉单聊。</p>
              </div>
              <button v-if="company" type="button" class="btn sm" data-routes :disabled="busy||!ready||locked"
                @click="guard(()=>{reset();routes=true})">{{active?'查看接收范围':'配置接收范围'}}</button>
            </div>
            <p v-if="!company" class="muted restriction" data-company-lock>
              <Icon name="lock" :size="14"/>团队单聊与群聊尚未开放。切换前需先关闭当前通知。
            </p>
          </section>
          <fieldset :disabled="!canEdit">
            <legend>什么时候发</legend>
            <label class="option">
              <input type="checkbox" v-model="draft.p0_enabled"/>
              <span>紧急异常即时提醒<small>仅提醒新出现的紧急异常，夜间合并到免打扰结束后。</small></span>
            </label>
            <label class="option">
              <input type="checkbox" v-model="draft.brief_enabled"/>
              <span>每日 {{draft.brief_time}} 晨报<small>汇总待处理、起量好词和暂缓判断的数据。</small></span>
            </label>
            <label class="option indent" v-if="draft.brief_enabled">
              <input type="checkbox" v-model="draft.send_empty" data-send-empty/>没有异常也报平安
            </label>
            <div class="times">
              <label class="field">免打扰开始<input type="time" v-model="draft.quiet_start" required/></label>
              <label class="field">免打扰结束<input type="time" v-model="draft.quiet_end" required/></label>
              <label class="field">每人每日上限
                <select v-model.number="draft.daily_limit" aria-label="每人每日上限">
                  <option v-for="n in 10" :key="n" :value="n">{{n}} 次</option>
                </select>
              </label>
            </div>
            <p class="muted">同时遵守个人免打扰时段。测试单聊和晨报也占用当日额度。</p>
            <p v-if="!eligible" class="invalid">{{draft.quiet_start===draft.quiet_end?
              '免打扰开始与结束时间不能相同。':'请至少选择一种通知。'}}</p>
          </fieldset>
          <fieldset :disabled="!canEdit">
            <legend>消息里显示什么</legend>
            <div v-if="data.max_mode==='SELF'" class="toolbar styles">
              <label><input type="radio" v-model="draft.detail" value="summary"/>产品与活动摘要</label>
              <label><input type="radio" v-model="draft.detail" value="minimal"/>仅提醒回站查看</label>
            </div>
            <p v-else class="muted">仅提醒回站查看，隐藏商品、活动、搜索词和金额。</p>
          </fieldset>
        </div>
        <MessagePreview :summary="draft.detail==='summary'" :instant="draft.p0_enabled"
          :morning="draft.brief_enabled" :send-empty="draft.send_empty"/>
        <footer class="toolbar">
          <span class="muted">{{dirty?'修改尚未生效':active?'设置已保存':'关闭期间不会向钉钉发送消息。'}}</span>
          <button v-if="dirty" type="button" class="btn ghost" :disabled="busy" @click="reset">撤销修改</button>
          <button v-if="!active" type="button" class="btn primary" data-start
            :disabled="!canStart" @click="ask('start')">开启通知</button>
          <button v-else type="submit" class="btn primary" data-save :disabled="!canEdit||!eligible||!dirty">
            {{busy?'正在保存…':'保存设置'}}
          </button>
        </footer>
      </form>
      <CompanyRoutes v-if="routes&&company&&ready" :channel="data" @close="routes=false" @saved="routes=false;reload()"/>
      <dialog ref="dialog" aria-labelledby="notify-question" @cancel.prevent="cancel">
        <div v-if="confirm" class="stack">
          <h2 id="notify-question">{{confirmText[confirm]}}</h2>
          <p v-if="confirm==='test'">仅向本人发送一条不含业务数据的测试消息，将消耗 1 次今日额度。发送后需等 10 分钟才能再次测试。</p>
          <p v-else-if="confirm==='stop'">已排队或延后的消息将取消，历史记录保留。重新开启后不会补发旧提醒。{{dirty?'未保存的修改将放弃。':''}}</p>
          <p v-else>开启后将按当前设置发送至{{recipient}}。已有紧急异常仅计入晨报，不会逐条补发。</p>
          <div class="toolbar confirm-actions">
            <button type="button" autofocus :disabled="busy" @click="cancel">取消</button>
            <button type="button" data-confirm :class="['btn',confirm==='stop'?'danger':'primary']"
              :disabled="busy||(confirm==='test'?!canTest:confirm==='stop'?!canClose:!canStart)" @click="send">
              {{busy?'正在提交…':'确认'+(confirm==='test'?'发送':confirm==='start'?'开启':'关闭')}}
            </button>
          </div>
        </div>
      </dialog>
    </template>
  </div>
</template>

<style scoped>
.notifications{gap:13px}
.notifications .strip,.notifications .status{margin:0}
.status{padding:14px 18px;gap:10px}
.status>.toolbar{gap:12px}
.status .badge{gap:7px;font-size:13px;padding:4px 10px;border-radius:20px}
.status i{width:7px;height:7px;border-radius:50%;background:currentColor}
.usage{color:var(--secondary);white-space:nowrap}
.settings{display:grid;grid-template-columns:minmax(0,1.4fr) minmax(280px,1fr);gap:20px 32px;align-items:start}
.editor{min-width:0;display:grid;gap:17px}
fieldset{border:none;padding:0;margin:0;min-width:0}
legend{font-size:14px;line-height:1.45;font-weight:650;color:var(--text);padding:0;margin-bottom:10px}
.recipient,.restriction,.option,.styles label{display:flex;align-items:center;gap:9px}
.recipient{margin-top:10px;gap:12px}
.recipient>div{min-width:0;overflow-wrap:anywhere;flex:1}
.recipient .btn{flex:none}
.avatar{display:grid;place-items:center;flex:none;width:36px;height:36px;border-radius:10px;
  background:var(--tint);color:var(--accent)}
.restriction{margin-top:9px;gap:5px}
.option,.styles label{cursor:pointer;align-items:start}
.option+.option{margin-top:9px}
.option input,.styles input{margin:4px 0 0}
.option small{display:block;color:var(--muted);line-height:1.6}
.option.indent{padding-left:22px;color:var(--secondary);font-size:12px}
.styles{gap:12px 24px}
.times{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:16px 0 7px}
.times input,.times select{width:100%}
.invalid{color:var(--danger);margin-top:5px}
footer{grid-column:1/-1;border-top:1px solid var(--line);padding-top:15px;justify-content:flex-end}
footer span,.notice span{margin-right:auto}
.confirm-actions{justify-content:flex-end}
@media(max-width:1100px){.settings{gap:18px;grid-template-columns:minmax(0,1fr)}}
@media(max-width:540px){
  .times{grid-template-columns:repeat(2,minmax(0,1fr))}
  .times label:last-child,.settings .btn.primary{grid-column:1/-1;width:100%}
  .recipient{flex-wrap:wrap}.recipient .btn{width:100%}
}
</style>
