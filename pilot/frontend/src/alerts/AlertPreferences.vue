<script setup lang="ts">
import {computed,ref} from 'vue'
import DrawerSurface from '../components/DrawerSurface.vue'
import Icon from '../components/Icon.vue'
import UnsavedPrompt from '../products/UnsavedPrompt.vue'
import { useEditGuard } from '../products/useEditGuard'
import { api, ApiError, session } from '../api'
import { toast } from '../motion'
import { endpoint, queues, type Preferences } from './model'
import { useAlerts } from './store'
import AlertParents from './AlertParents.vue'

const alerts=useAlerts()
const panel=ref<InstanceType<typeof DrawerSurface>>()
const emit=defineEmits<{closed:[]}>()
const initial=ref(alerts.summary!.preferences)
const draft=ref({...initial.value})
const dirty=computed(()=>JSON.stringify(initial.value)!==JSON.stringify(draft.value))
const busy=ref(false)
const error=ref('')
const conflict=ref(false)
const {asking,guard,keep,discard}=useEditGuard(()=>dirty.value,()=>busy.value)
function dismiss(){guard(()=>panel.value?.close())}
function restore(){
  if(!alerts.summary)return
  initial.value=alerts.summary.preferences
  draft.value={...initial.value}
  error.value=''
  conflict.value=false
}
async function save(){
  if(!dirty.value||busy.value||!alerts.read)return
  busy.value=true
  error.value=''
  try{
    const prefs=await api<Preferences>(endpoint+'me/preferences',{method:'PUT',body:JSON.stringify(draft.value)})
    initial.value=prefs
    draft.value={...prefs}
    await alerts.reload()
    panel.value?.close()
    toast('已保存个人提醒偏好')
  }catch(e){
    conflict.value=e instanceof ApiError&&e.status===409
    error.value=conflict.value?'偏好已在另一处更改，请重新载入后再调整。':'暂时无法确认保存结果，请重新打开后核对。'
    if(conflict.value)await alerts.reload()
  }finally{busy.value=false}
}
</script>
<template>
  <DrawerSurface ref="panel" title-id="preference-heading" @dismiss="dismiss" @closed="emit('closed')">
    <form class="stack" @submit.prevent="save">
      <div class="panel-head">
        <h2 id="preference-heading">个人提醒偏好 · {{session?.user.username}}</h2>
        <button class="btn ghost sm" type="button" aria-label="关闭" :disabled="busy" @click="dismiss"><Icon name="x"/></button>
      </div>
      <p class="muted">仅影响您自己的界面与提醒，不改变团队处理记录。</p>
      <fieldset :disabled="busy" class="stack">
        <label class="option">
          <span>只看紧急异常红点<small>关闭后，一般异常也计入顶栏红点数字</small></span>
          <input type="checkbox" role="switch" v-model="draft.urgent_only"/>
        </label>
        <div class="field">夜间免打扰时段（北京时间）
          <div class="toolbar">
            <input type="time" aria-label="免打扰开始" v-model="draft.quiet_start" required>
            至
            <input type="time" aria-label="免打扰结束" v-model="draft.quiet_end" required>
          </div>
          <span class="muted">期间保留待处理数量，不主动提示更新。</span>
        </div>
        <label class="field">进入预警中心时默认查看
          <select v-model="draft.queue">
            <option v-for="(name,value) in queues" :key="value" :value="value">{{name}}</option>
          </select>
        </label>
        <div class="field">关注的产品
          <small>可在预警中心快速筛选关注的产品，其他负责产品仍会正常提醒。</small>
          <AlertParents multiple :selected="draft.parents" @pick="draft.parents=$event"/>
        </div>
      </fieldset>
      <p v-if="error" class="notice warning" role="alert">
        {{error}} <button v-if="conflict" type="button" class="btn sm" :disabled="busy" @click="restore">载入最新偏好</button>
      </p>
      <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
      <div v-else class="toolbar foot">
        <button class="btn" type="button" @click="dismiss" :disabled="busy">取消</button>
        <button class="btn primary" type="submit" :disabled="busy||!dirty||conflict">{{busy?'保存中…':'保存'}}</button>
      </div>
    </form>
  </DrawerSurface>
</template>
<style scoped>
.panel-head{margin-bottom:0}
fieldset{min-width:0;border:0;padding:0;margin:0}
h2{overflow-wrap:anywhere;min-width:0;flex:1}
.option{cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:9px;font-weight:600}
.option input{width:18px;height:18px}
small{display:block;color:var(--muted);font-size:12px;font-weight:400}
.foot{justify-content:flex-end;position:sticky;bottom:0;background:var(--surface);padding-block:10px}
</style>
