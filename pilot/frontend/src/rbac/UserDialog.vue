<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { mutation, mutate, roleName, scopeName, type Audience, type Roles, type Scope, type User } from './model'
import Modal from './Modal.vue'
import NewPassword from './NewPassword.vue'
import ScopePicker from './ScopePicker.vue'

const props=defineProps<{roles:Roles;user?:User;last:boolean;self:boolean}>()
const emit=defineEmits<{close:[refresh:boolean];saved:[message:string]}>()
const original=props.user
const username=ref(original?.username||'')
const normalized=computed(()=>username.value.trim().toLowerCase())
const validName=computed(()=>/^[a-z0-9][a-z0-9_.-]{2,63}$/.test(normalized.value))
const display=ref(original?.display_name||'')
const password=ref('')
const inputs=ref<InstanceType<typeof NewPassword>>()
const role=ref(original?.role||props.roles.items.find(r=>r.code==='viewer')?.code||'')
const selected=computed(()=>props.roles.items.find(r=>r.code===role.value))
const oldRole=props.roles.items.find(r=>r.code===original?.role)
const scope=ref<Scope>({scope_mode:original?.scope_mode||'CUSTOM_ASIN',scope_keys:[...(original?.scope_keys||[])]})
const active=ref(original?.active??true)
const preview=ref<Audience>()
const heading=ref<HTMLElement>()
const {busy,issue,locked,save}=mutation()
const changedProfile=computed(()=>!original||role.value!==original.role||original.active!==active.value||
  display.value.trim()!==original.display_name)
const changedScope=computed(()=>!original||scope.value.scope_mode!==original.scope_mode||
  scope.value.scope_keys.length!==original.scope_keys.length||
  !scope.value.scope_keys.every(k=>original.scope_keys.includes(k)))
const invalid=computed(()=>!selected.value||!display.value.trim()||(!changedProfile.value&&!changedScope.value)||
  (!original&&(!validName.value||!inputs.value?.valid))||
  (props.last&&(!active.value||!selected.value.is_admin))||
  (selected.value.is_admin&&scope.value.scope_mode!=='ALL_PILOT')||
  (scope.value.scope_mode!=='ALL_PILOT'&&!scope.value.scope_keys.length))

const existing=new Set(original?.active?original.parents:[])
const effective=computed(()=>new Set(active.value?preview.value?.parents:[]))
const added=computed(()=>[...effective.value].filter(key=>!existing.has(key)))
const removed=computed(()=>[...existing].filter(key=>!effective.value.has(key)))
const before=original?.active?oldRole?.permissions??[]:[]
const after=computed(()=>active.value?selected.value?.permissions??[]:[])
const changes=computed(()=>props.roles.permissions.filter(p=>before.includes(p.code)!==after.value.includes(p.code)))

watch([username,display,password,role,scope,active],()=>{preview.value=undefined})
function review() {
  if(invalid.value||preview.value)return
  void save(signal=>mutate<Audience>('/users/preview','POST',scope.value,signal),value=>{
    preview.value=value
    void nextTick(()=>heading.value?.focus())
  })
}
function apply() {
  if(!preview.value||invalid.value)return
  const fields={display_name:display.value.trim(),role:role.value,active:active.value,...scope.value}
  void save(signal=>{
    if(!original)return mutate('/users','POST',{...fields,username:normalized.value,password:password.value},signal)
    const route='/users/'+encodeURIComponent(original.id)
    if(!changedProfile.value)return mutate(route+'/scope','PUT',{...scope.value,auth_version:original.auth_version},signal)
    return mutate(route,'PUT',{...fields,auth_version:original.auth_version},signal)
  },()=>emit('saved',(original?'已更新账号 ':'已创建账号 ')+normalized.value+'。'))
}
const modal=ref<InstanceType<typeof Modal>>()
const initialRole=role.value
const dirty=computed(()=>!locked.value && (original ? changedProfile.value||changedScope.value :
  !!(username.value||display.value||password.value||inputs.value?.dirty||role.value!==initialRole||
    scope.value.scope_mode!=='CUSTOM_ASIN'||scope.value.scope_keys.length||!active.value)))
</script>
<template>
  <Modal ref="modal" :dirty="dirty" :title="original?'编辑账号':'新增账号'" :busy="busy" wide @close="emit('close',locked)"
         :subtitle="preview?'第 2 步 · 核对生效后的权限和商品范围':'第 1 步 · 选择角色和可见商品'">
    <form v-show="!preview" id="rb-user" method="post" autocomplete="off" @submit.prevent="review">
      <fieldset class="stack" :disabled="busy||locked">
        <div class="rb-grid">
          <label class="field">登录账号
            <input v-model="username" required name="username" maxlength="64" autocomplete="off"
                   :disabled="!!original" autocapitalize="none" spellcheck="false" placeholder="3 至 64 个字符"/>
            <small v-if="!original" class="rb-hint" :class="{invalid:username&&!validName}">
              3 至 64 个字符，以英文字母或数字开头，可包含点、短横线、下划线，统一转小写。
            </small>
          </label>
          <label class="field">显示姓名
            <input v-model="display" required name="display_name" maxlength="64" placeholder="便于同事识别"/>
          </label>
        </div>
        <NewPassword v-if="!original" v-model="password" ref="inputs" :username="normalized"/>
        <div class="rb-grid">
          <label class="field">功能角色
            <select v-model="role" name="role" required :disabled="last">
              <option disabled value="">请选择角色</option>
              <option v-for="r in roles.items" :key="r.code" :value="r.code">{{r.name}} · {{r.code}}</option>
            </select>
          </label>
          <label class="field">账号状态
            <select v-model="active" name="active" :disabled="last">
              <option :value="true">启用</option><option :value="false">停用</option>
            </select>
          </label>
        </div>
        <p v-if="last" class="notice warning">仅剩这一位启用中的超级管理员，暂不可更换角色或停用。</p>
        <ScopePicker :admin="!!selected?.is_admin" v-model="scope"/>
      </fieldset>
    </form>
    <template v-if="preview">
      <section class="rb-diff" data-scope-diff>
        <h3 tabindex="-1" ref="heading">{{display.trim()}} · {{normalized}}</h3>
        <p v-if="original">
          原授权　{{original.display_name}} · {{original.active?'启用':'停用'}} ·
          {{roleName(roles.items,original.role)}} · {{scopeName(original.scope_mode,original.scope_keys)}}
        </p>
        <p>新授权　{{display.trim()}} · {{active?'启用':'停用'}} · {{selected?.name}} ·
          {{scopeName(scope.scope_mode,scope.scope_keys)}}</p>
        <p v-if="!active">停用期间没有访问权限。重新启用后将按此范围开放 {{preview.parent_count}} 个父体。</p>
        <div><b>生效功能　{{before.length}} → {{after.length}} 项</b></div>
        <div v-if="changes.length" class="rb-chips">
          <span v-for="p in changes" :key="p.code" class="badge" :title="p.code"
                :class="after.includes(p.code)?'success':'danger'">
            {{after.includes(p.code)?'＋':'−'}} {{p.label}}
          </span>
        </div>
        <p v-else>可用功能无变化。</p>
        <div><b>可见父体　{{existing.size}} → {{effective.size}} 个</b></div>
        <div class="rb-limited">
          <p v-if="added.length">新增 {{added.length}} 个　<span class="mono">{{added.join('、')}}</span></p>
          <p v-if="removed.length">移除 {{removed.length}} 个　<span class="mono">{{removed.join('、')}}</span></p>
          <p v-if="!removed.length&&!added.length">当前可见父体无变化。</p>
        </div>
        <details v-if="preview.parents.length">
          <summary>查看新授权的 {{preview.parent_count}} 个父体</summary>
          <div class="rb-limited mono">{{preview.parents.join('、')}}</div>
        </details>
        <details v-if="original&&original.parents.length">
          <summary>查看原授权的 {{original.parent_count}} 个父体</summary>
          <div class="rb-limited mono">{{original.parents.join('、')}}</div>
        </details>
      </section>
      <p v-if="selected?.is_admin&&!oldRole?.is_admin" class="notice warning">该账号将获得超级管理员权限，可管理其他账号及全部试点数据。</p>
      <p v-if="original" class="notice warning">
        {{self?'你正在修改自己的账号，确认后当前登录将失效。':'保存后该账号的现有登录会话会立即失效。'}}
      </p>
    </template>
    <div v-if="issue" class="notice danger" role="alert">{{issue}}</div>
    <template #footer>
      <button v-if="!preview||locked" :disabled="busy" @click="modal?.close()">{{locked?'返回并刷新':'取消'}}</button>
      <button v-else :disabled="busy" @click="preview=undefined;issue=''">返回修改</button>
      <button v-if="!preview" form="rb-user" data-preview class="btn primary" :disabled="busy||invalid||locked">
        {{busy?'正在核对…':'核对变更'}}
      </button>
      <button v-else type="button" class="btn primary" data-save :disabled="busy||invalid||locked" @click="apply">
        {{busy?'正在保存…':original?'确认保存':'确认创建'}}
      </button>
    </template>
  </Modal>
</template>
<style scoped>
.rb-hint.invalid{color:var(--warning)}
</style>
