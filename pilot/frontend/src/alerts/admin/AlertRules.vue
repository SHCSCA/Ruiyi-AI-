<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { api } from '../../api'
import { toast } from '../../motion'
import SegmentedControl from '../../components/SegmentedControl.vue'
import StateFeedback from '../../components/StateFeedback.vue'
import UnsavedPrompt from '../../products/UnsavedPrompt.vue'
import { mutation,read } from '../../rbac/model'
import { cards,fields,root,draftOf,type Draft,type Forecast,type Settings } from './rules'
import ProductOverrides from './ProductOverrides.vue'

const Schedules=defineAsyncComponent(()=>import('./Schedules.vue'))
const emit=defineEmits<{form:[dirty:boolean,locked:boolean]}>()
const sub=ref('global')
const days=ref(30)
const current=read<Settings>(()=>root+'rules')
const {data,loading,problem,denied}=current
const draft=ref<Draft>()
const form=ref<HTMLFormElement>()
const result=ref<Forecast>()
const pending=ref<'preview'|'save'>()
const focusEditor=ref(false)
const reloadPrompt=ref(false)
const {busy,locked,issue,save}=mutation()
const dirty=computed(()=>!!draft.value&&!!data.value&&JSON.stringify(draft.value)!==JSON.stringify(draftOf(data.value)))
watch([dirty,busy,focusEditor],()=>emit('form',dirty.value,busy.value||focusEditor.value),{immediate:true})
function reset(){
  if(data.value)draft.value=draftOf(data.value)
  reloadPrompt.value=false
  if(!locked.value)issue.value=''
}
watch(data,reset)
watch([draft,days],()=>{result.value=undefined},{deep:true})
function reload(){
  locked.value=false
  issue.value=''
  reloadPrompt.value=false
  draft.value=undefined
  current.reload()
}
const delta=computed(()=>result.value?result.value.after.hits-result.value.before.hits:0)
function submit(action:'preview'|'save'){
  if(!draft.value||!form.value?.reportValidity()||busy.value||locked.value)return
  pending.value=action
  result.value=undefined
  if(action==='preview'){
    const body=JSON.stringify({...draft.value,days:days.value})
    void save(signal=>api<Forecast>(root+'backtest',{method:'POST',body,signal}),r=>{result.value=r})
  }else{
    const body=JSON.stringify(draft.value)
    void save(signal=>api<Settings>(root+'rules',{method:'PUT',body,signal}),r=>{
      data.value=r
      toast('预警规则与产品例外已保存')
    })
  }
}
</script>

<template>
  <div class="stack">
    <div class="panel-head tabs">
      <SegmentedControl v-model="sub" label="规则与分时设置" :options="[
        {value:'global',label:'全店预警规则与产品例外',disabled:focusEditor},
        {value:'plans',label:'分时策略区间登记',disabled:busy}]"/>
      <span class="badge info">全店统一规则 · 仅管理员可调整</span>
    </div>
    <template v-if="sub==='global'">
      <StateFeedback v-if="loading" state="loading"/>
      <StateFeedback v-else-if="problem" :state="denied?'forbidden':'error'" :message="problem" @retry="reload"/>
      <template v-else-if="draft&&data">
        <div class="panel-head tools">
          <p class="muted">{{dirty?'有修改未保存，可先用历史数据试算。':'可用历史数据试算提醒数量，不会发出提醒。'}}</p>
          <div class="toolbar">
            <select v-model.number="days" aria-label="试算天数" :disabled="busy">
              <option :value="7">近 7 天</option><option :value="30">近 30 天</option>
            </select>
            <button type="button" class="btn sm" :disabled="busy||locked" data-backtest @click="submit('preview')">
              {{busy&&pending==='preview'?'正在试算…':'用历史数据试算'}}
            </button>
            <button v-if="dirty" type="button" class="btn sm ghost" :disabled="busy" @click="reset">撤销修改</button>
            <button type="submit" form="alert-rules" class="btn sm primary" :disabled="busy||locked||!dirty">
              {{busy&&pending==='save'?'正在保存…':'保存规则'}}
            </button>
          </div>
        </div>
        <div v-if="issue" class="notice warning toolbar" role="alert">
          {{issue}}
          <button v-if="locked" type="button" class="btn sm" @click="dirty?(reloadPrompt=true):reload()">重新载入</button>
        </div>
        <UnsavedPrompt v-if="reloadPrompt" @keep="reloadPrompt=false" @discard="reload"/>
        <section v-if="result" class="notice forecast" role="status">
          <div v-for="(score,key) in result" :key="key">
            <span class="muted">{{key==='before'?'当前规则':'调整后'}} · 近 {{days}} 天</span>
            <b>{{score.eligible?score.hits+' 条提醒':'暂无可评数据'}}</b>
            <span>可评 {{score.eligible}} 项 · 待同步 {{score.waiting}} 项</span>
          </div>
          <p>{{!result.before.eligible||!result.after.eligible?'资料不足，暂不比较提醒数量。':
            delta===0?'提醒数量无变化。':(delta>0?'增加 ':'减少 ')+Math.abs(delta)+' 条提醒。'}}
            <small>只比较可核对的历史数据，本次试算不改变线上规则。</small></p>
        </section>
        <form id="alert-rules" ref="form" @submit.prevent="submit('save')">
          <fieldset class="rules" :disabled="busy||locked">
            <article v-for="(card,index) in cards" :key="card.id" class="panel">
              <div class="panel-head">
                <div><h3>{{index+1}}. {{card.name}}</h3><p>{{card.hint}}</p></div>
                <label class="switch">
                  <input type="checkbox" v-model="draft.rules[card.id]" :aria-label="card.name+'启用'"/>
                  <i aria-hidden="true"/>启用
                </label>
              </div>
              <div class="fields">
                <label class="field" v-for="key in card.fields" :key="key">{{fields[key].name}}
                  <input type="number" v-model.number="draft.rules[key]" :name="key" :min="fields[key].min"
                         :max="fields[key].max" :step="fields[key].step" required/>
                </label>
                <template v-if="card.id==='rank'">
                  <label class="field">监测范围
                    <select v-model="draft.rules.rank_scope" name="rank_scope">
                      <option value="both">自然位与广告位分开监测</option>
                      <option value="organic">仅监测自然位</option>
                    </select>
                  </label>
                  <label class="field">重回首页后<input value="自动标记恢复" readonly/></label>
                </template>
              </div>
            </article>
          </fieldset>
        </form>
        <p class="muted">
          沿用「规则与模型配置」中的无单点击门槛 {{data.click_waste==null?'待同步':data.click_waste+' 次'}}，
          扩量 ACOS 上限 {{data.scale_acos_max==null?'待同步':data.scale_acos_max+'%'}}。产品目标 ACOS 仍由产品设置决定。
        </p>
        <ProductOverrides v-model="draft.overrides" :rules="draft.rules" :locked="busy||locked"
          @editing="focusEditor=$event"/>
      </template>
    </template>
    <Schedules v-else @editing="focusEditor=$event"/>
  </div>
</template>
<style scoped>
.tabs,.tools,.panel .panel-head{margin-bottom:0}
.tools .toolbar{justify-content:flex-end}
.rules,.fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:13px;min-width:0}
.rules{margin:0;border:none;padding:0}
.rules article{display:flex;flex-direction:column;justify-content:space-between;padding:15px 17px;gap:12px}
.fields{gap:10px}
.fields select,.fields input{width:100%;min-height:32px}
.switch{display:inline-flex;align-items:center;gap:6px;cursor:pointer;position:relative;font-size:12px}
.switch input{position:absolute;inset:0;opacity:0;cursor:pointer}
.switch i{display:block;width:32px;height:18px;padding:2px;border-radius:20px;background:var(--muted)}
.switch i::after{content:"";display:block;width:14px;height:14px;border-radius:50%;background:white;
  transition:transform var(--t-fast) var(--ease-spring)}
.switch :checked+i{background:var(--brand)}
.switch :checked+i::after{transform:translateX(14px)}
.switch :focus-visible+i{outline:3px solid var(--aqua);outline-offset:2px}
.forecast{display:grid;grid-template-columns:1fr 1fr 1.2fr;gap:12px;animation:surface-in var(--fast)}
.forecast b,.forecast small{display:block}.forecast b{font-size:17px}
@media(max-width:1100px){.rules{grid-template-columns:1fr}}
@media(max-width:650px){.fields,.forecast{grid-template-columns:1fr}}
</style>
