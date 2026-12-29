<script setup lang="ts">
import { computed, ref } from 'vue'
import { mutation, mutate, type User } from './model'
import Modal from './Modal.vue'
import NewPassword from './NewPassword.vue'

const props=defineProps<{kind:'toggle'|'reset'|'delete';user:User;self:boolean}>()
const emit=defineEmits<{close:[refresh:boolean];saved:[message:string]}>()
const password=ref('')
const challenge=ref('')
const inputs=ref<InstanceType<typeof NewPassword>>()
const {busy,issue,locked,save}=mutation()
const deleting=props.kind==='delete'
const reset=props.kind==='reset'
const title=deleting?'删除账号':reset?'重置密码':props.user.active?'停用账号':'启用账号'
const invalid=computed(()=>busy.value||locked.value||
  (deleting&&challenge.value!==props.user.username)||(reset&&!inputs.value?.valid))
function perform() {
  if(invalid.value)return
  const route='/users/'+encodeURIComponent(props.user.id)
  const auth_version=props.user.auth_version
  void save(signal=>{
    if(deleting)return mutate(route+'?auth_version='+auth_version,'DELETE',undefined,signal)
    if(reset)return mutate(route+'/reset-password','POST',{password:password.value,auth_version},signal)
    return mutate(route,'PUT',{active:!props.user.active,auth_version},signal)
  },()=>emit('saved',props.user.display_name+'（'+props.user.username+'）已完成'+title+'。'))
}
const modal=ref<InstanceType<typeof Modal>>()
const dirty=computed(()=>!locked.value && !!(challenge.value||password.value||inputs.value?.dirty))
</script>
<template>
  <Modal ref="modal" :dirty="dirty" :busy="busy" :title="title" @close="emit('close',locked)">
    <div class="rb-name">{{user.display_name}} <span class="rb-code">{{user.username}}</span></div>
    <form class="stack" id="account-action" method="post" @submit.prevent="perform" autocomplete="off">
      <div v-if="deleting" class="notice danger">删除后账号将不能再登录，保留历史审计记录。若只需暂时限制访问，请选择停用。</div>
      <div v-else-if="reset" class="notice warning">重置后，原密码和该账号已登录的会话立即失效。</div>
      <div v-else-if="user.active" class="notice warning">停用后，该账号将立即退出并暂停访问。可在账号列表重新启用。</div>
      <div v-else class="notice">启用后，该账号可按原有角色与数据范围重新登录。</div>
      <p v-if="self" class="rb-name">你正在操作自己的账号，确认后当前登录将失效。</p>
      <NewPassword v-if="reset" ref="inputs" v-model="password" :username="user.username" :disabled="busy||locked"/>
      <label v-if="deleting" class="field">输入登录账号 {{user.username}} 以确认删除
        <input v-model.trim="challenge" required maxlength="64" name="challenge" :disabled="busy||locked"/>
      </label>
      <div v-if="issue" class="notice danger" role="alert">{{issue}}</div>
    </form>
    <template #footer>
      <button type="button" @click="modal?.close()" :disabled="busy">{{locked?'返回并刷新':'取消'}}</button>
      <button form="account-action" data-save class="btn" :class="deleting||(!reset&&user.active)?'danger':'primary'"
              :disabled="invalid">{{busy?'正在处理…':'确认'+title}}</button>
    </template>
  </Modal>
</template>
