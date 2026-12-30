<script setup lang="ts">
import { computed, ref } from 'vue'
import { mutation,mutate,type Permission,type Role } from './model'
import Modal from './Modal.vue'
import PermissionGrid from './PermissionGrid.vue'
import { useAlerts } from '../alerts/store'
const alerts=useAlerts()
const props=defineProps<{role?:Role;permissions:Permission[];deleting:boolean}>()
const emit=defineEmits<{close:[refresh:boolean];saved:[code:string,message:string]}>()
const {busy,issue,locked,save}=mutation()
const title=props.deleting?'删除角色':props.role?'编辑角色':'新增自定义角色'
const code=ref(props.role?.code||'')
const name=ref(props.role?.name||'')
const picked=ref(props.role?[...props.role.permissions]:[])
const challenge=ref('')
const additions=computed(()=>props.permissions.filter(p=>picked.value.includes(p.code)&&!props.role?.permissions.includes(p.code)))
const removals=computed(()=>props.permissions.filter(p=>!picked.value.includes(p.code)&&props.role?.permissions.includes(p.code)))
const hasRead=computed(()=>props.permissions.some(p=>!p.admin_only&&p.code.endsWith(':read')&&picked.value.includes(p.code)))
const validCode=computed(()=>/^[a-z][a-z0-9_]{1,31}$/.test(code.value))
const invalid=computed(()=>{
  if(props.role?.builtin||busy.value||locked.value)return true
  if(props.deleting)return !props.role||!!props.role.user_count||challenge.value!==props.role.code
  return !validCode.value||!name.value.trim()||!hasRead.value||
    (!additions.value.length&&!removals.value.length&&name.value.trim()===props.role?.name)
})
function perform() {
  if(invalid.value)return
  const role=props.role
  const fields={name:name.value.trim(),permissions:picked.value}
  void save(signal=>{
    if(!role)return mutate('/roles','POST',{...fields,code:code.value},signal)
    const route='/roles/'+encodeURIComponent(role.code)
    if(props.deleting)return mutate(route+'?revision='+role.revision,'DELETE',undefined,signal)
    return mutate(route,'PUT',{...fields,revision:role.revision},signal)
  },()=>emit('saved',props.deleting?'':code.value,'已'+(props.deleting?'删除':role?'更新':'创建')+'角色「'+name.value.trim()+'」。'))
}
const modal=ref<InstanceType<typeof Modal>>()
const dirty=computed(()=>!locked.value && !!(challenge.value||name.value!==(props.role?.name||'')||
  code.value!==(props.role?.code||'')||additions.value.length||removals.value.length))
</script>
<template>
  <Modal ref="modal" :dirty="dirty" :title="title" :busy="busy" :wide="!deleting" @close="emit('close',locked)">
    <form id="rb-role" method="post" @submit.prevent="perform" autocomplete="off">
      <fieldset class="stack" :disabled="busy||locked">
        <template v-if="deleting">
          <div class="notice danger">删除后无法继续分配「{{name}}」，历史审计记录将保留。</div>
          <label class="field">输入角色代码 {{code}} 以确认删除
            <input required v-model.trim="challenge" maxlength="32" name="challenge"/>
          </label>
        </template>
        <template v-else>
          <div class="rb-grid">
            <label class="field">角色名称
              <input v-model="name" name="name" required maxlength="64" placeholder="输入角色名称"/>
            </label>
            <label class="field">角色代码
              <input v-model.trim="code" name="code" required maxlength="32" minlength="2"
                     pattern="[a-z][a-z0-9_]{1,31}" placeholder="小写字母开头，可含数字和下划线" :disabled="!!role"/>
              <small class="rb-hint" v-if="!validCode&&code">请输入 2 至 32 个字符，仅含小写字母、数字与下划线。</small>
            </label>
          </div>
          <p v-if="role&&role.user_count" class="notice warning">
            关联 {{role.user_count}} 个账号。保存后，关联账号需重新登录。
          </p>
          <PermissionGrid :permissions="permissions" :selected="picked" @change="picked=$event"/>
          <p v-if="alerts.admin" class="rb-hint">{{role?'本次仅修改业务权限。':'创建角色后，'}}请在角色页单独设置异常预警权限。</p>
          <div class="rb-diff">
            <h3>已选择 {{picked.length}} / {{permissions.length}} 项权限</h3>
            <p v-if="!hasRead">请至少选择一项运营工作台的读取权限。</p>
            <p v-if="role&&name.trim()!==role.name">名称　{{role.name}} → {{name.trim()||'待填写'}}</p>
            <p v-if="additions.length">新增　{{additions.map(item=>item.label).join('、')}}</p>
            <p v-if="removals.length">移除　{{removals.map(item=>item.label).join('、')}}</p>
          </div>
        </template>
      </fieldset>
      <div v-if="issue" class="notice danger" role="alert">{{issue}}</div>
    </form>
    <template #footer>
      <button type="button" :disabled="busy" @click="modal?.close()">{{locked?'返回并刷新':'取消'}}</button>
      <button form="rb-role" data-save class="btn" :class="deleting?'danger':'primary'" :disabled="invalid">
        {{busy?'正在保存…':deleting?'确认删除':role?'确认保存':'确认创建'}}
      </button>
    </template>
  </Modal>
</template>
