<script setup lang="ts">
import { computed, ref } from 'vue'
import { path, read, type Roles } from './model'
import Icon from '../components/Icon.vue'
import StateFeedback from '../components/StateFeedback.vue'
import PermissionGrid from './PermissionGrid.vue'
import RoleDialog from './RoleDialog.vue'
import AlertCapabilities from './AlertCapabilities.vue'
const {data,loading,problem,denied,reload}=read<Roles>(()=>path('/roles'))
const picked=ref('')
const selected=computed(()=>data.value?.items.find(r=>r.code===picked.value)||data.value?.items[0])
const operation=ref<'create'|'edit'|'delete'>()
const result=ref('')
function close(refresh=false) {
  operation.value=undefined
  if(refresh)reload()
}
function saved(code:string,message:string) {
  picked.value=code
  result.value=message
  close(true)
}
</script>
<template>
  <div class="stack">
    <div v-if="result" class="notice success rb-alert rb-toast" role="status">{{result}}
      <button aria-label="收起提示" class="btn ghost sm" @click="result=''"><Icon name="x"/></button>
    </div>
    <StateFeedback v-if="loading" state="loading" title="正在读取角色和功能权限"/>
    <StateFeedback v-else-if="problem" :state="denied?'forbidden':'error'" :message="problem" @retry="reload"/>
    <div v-else-if="data&&selected" class="roles-layout">
      <section class="panel stack" aria-labelledby="rb-roles">
        <div class="panel-head">
          <h2 class="rb-title" id="rb-roles">角色列表 <span class="badge">{{data.items.length}}</span></h2>
          <button class="btn primary" data-add-role @click="operation='create'">＋ 新增自定义角色</button>
        </div>
        <div class="roles">
          <button v-for="r in data.items" :key="r.code" :data-rbac-role="r.code" :aria-pressed="selected.code===r.code"
                  @click="picked=r.code">
            <span class="rb-name">{{r.name}}</span>
            <span v-if="r.builtin" class="badge"><Icon name="lock" :size="12"/>内置</span>
            <span v-else class="badge info">自定义</span>
            <span class="rb-code">{{r.code}}</span>
            <span class="rb-hint">{{r.user_count}} 个账号</span>
          </button>
        </div>
        <p class="rb-hint">系统内置角色的业务权限受保护。需要调整时，可新建自定义角色后分配给账号。</p>
      </section>
      <section class="panel stack" aria-labelledby="rb-matrix">
        <div class="panel-head">
          <div class="rb-content">
            <h2 id="rb-matrix">{{selected.name}} · 功能权限矩阵</h2>
            <p>已授权 {{selected.permissions.length}} / {{data.permissions.length}} 项 · 关联 {{selected.user_count}} 个账号</p>
          </div>
          <span v-if="selected.builtin" class="badge"><Icon name="lock" :size="13"/>内置业务权限只读</span>
          <div class="toolbar" v-else>
            <button class="btn" data-edit-role @click="operation='edit'">编辑角色</button>
            <button class="btn danger" :disabled="!!selected.user_count" data-delete-role
                    @click="operation='delete'">删除角色</button>
          </div>
        </div>
        <p class="rb-hint" v-if="!selected.builtin&&selected.user_count">删除前请先为关联账号分配其他角色。</p>
        <PermissionGrid :inactive="!!operation" :permissions="data.permissions" :selected="selected.permissions" readonly/>
        <AlertCapabilities :role="selected" :inactive="!!operation"/>
      </section>
      <RoleDialog v-if="operation" :role="operation==='create'?undefined:selected" :deleting="operation==='delete'"
                  :permissions="data.permissions" @saved="saved" @close="close"/>
    </div>
    <StateFeedback v-else state="empty" title="暂无可用角色"/>
  </div>
</template>
<style scoped>
.roles-layout{display:grid;grid-template-columns:minmax(310px,30%) minmax(0,1fr);align-items:start;gap:16px}
.roles{display:grid;gap:8px;max-height:55vh;overflow:auto;padding:5px;margin:-5px}
.roles button{display:grid;grid-template-columns:minmax(0,1fr) auto;text-align:left;
  border:1px solid var(--line);border-radius:9px;gap:5px 10px;padding:13px}
.roles button[aria-pressed=true]{background:var(--tint);border-color:var(--brand)}
.roles button[aria-pressed=true] .rb-name{color:var(--accent)}
.roles button span:nth-child(even){justify-self:end}
.roles .rb-hint{font-weight:400}
@media(max-width:1150px){
  .roles-layout{grid-template-columns:minmax(0,1fr)}
  .roles{grid-template-columns:repeat(auto-fit,minmax(min(200px,100%),1fr));max-height:220px}
}
</style>
