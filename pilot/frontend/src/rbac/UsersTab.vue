<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { session } from '../api'
import StateFeedback from '../components/StateFeedback.vue'
import Icon from '../components/Icon.vue'
import { bj,path,read,roleName,scopeName,type User,type Users,type Roles } from './model'
import UserDialog from './UserDialog.vue'
import AccountAction from './AccountAction.vue'
import Pager from './Pager.vue'

const query=ref('')
const page=ref(1)
watch(query,()=>{page.value=1})
const {data,loading,denied,problem,reload}=read<Users>(
  ()=>path('/users',{q:query.value.trim(),page:page.value,page_size:20}),250)
const {data:roles,loading:waiting,problem:roleIssue,denied:blocked,reload:refresh}=read<Roles>(()=>path('/roles'))
const current=computed(()=>session.value?.user.username)
const selected=shallowRef<User>()
const editing=ref(false)
const action=shallowRef<{user:User;kind:'reset'|'toggle'|'delete'}>()
const result=ref('')
function last(user?:User) {
  return !!(user?.active && roles.value?.items.some(r=>r.is_admin&&r.code===user.role) &&
    (data.value?.admin_count??0)<=1)
}
function edit(user?:User) {
  selected.value=user
  result.value=''
  editing.value=true
}
function close(refreshList=false) {
  editing.value=false
  selected.value=undefined
  action.value=undefined
  if(refreshList){refresh();reload()}
}
function saved(message:string) {
  const user=selected.value || action.value?.user
  if(user && user.username===current.value) {
    session.value=null
    location.replace('/login')
    return
  }
  if(!user)query.value=''
  if(action.value?.kind==='delete'&&data.value?.items.length===1&&page.value>1)page.value--
  result.value=message
  close(true)
}
</script>
<template>
  <section class="panel stack" aria-labelledby="rb-users">
    <div class="panel-head">
      <div>
        <h2 class="rb-title" id="rb-users">账号列表 <span v-if="data" class="badge">{{data.total}}</span></h2>
        <p>角色决定可用功能，数据范围决定可见的父体及其子体。</p>
      </div>
      <div class="toolbar">
        <input v-model="query" type="search" maxlength="64" placeholder="搜索账号、姓名或角色代码" aria-label="搜索账号、姓名或角色代码"/>
        <button class="btn primary" data-add-user :disabled="!roles||!data" @click="edit()">＋ 新增账号</button>
      </div>
    </div>
    <div v-if="result" class="notice success rb-alert rb-toast" role="status">
      {{result}}<button class="btn ghost sm" aria-label="收起提示" @click="result=''"><Icon name="x"/></button>
    </div>
    <StateFeedback v-if="problem||roleIssue" :state="denied||blocked?'forbidden':'error'"
                   :message="problem||roleIssue" @retry="refresh();reload()"/>
    <StateFeedback v-else-if="loading||waiting" state="loading" title="正在核对账号与权限"/>
    <template v-else-if="data&&roles">
      <div v-if="data.admin_count<=1" class="notice warning">
        仅剩一位启用中的超级管理员。请先启用另一位超级管理员，再停用、删除或更换当前管理员的角色。
      </div>
      <div v-if="data.items.length" class="table-wrap rb-list">
        <table aria-label="账号与数据范围">
          <thead><tr><th>姓名 / 登录账号</th><th>角色</th><th>数据范围</th>
            <th>状态</th><th>最近登录 · 北京时间</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="u in data.items" :key="u.id" :data-rbac-user="u.username">
              <td class="wrap">
                <div class="rb-chips"><span class="rb-name">{{u.display_name}}</span>
                  <small v-if="u.username===current" class="badge info">本人</small>
                </div>
                <div class="rb-code">{{u.username}}</div>
              </td>
              <td class="wrap"><span class="badge" :class="{info:roles.items.some(r=>r.code===u.role&&r.is_admin)}">
                {{roleName(roles.items,u.role)}}
              </span></td>
              <td class="wrap">
                {{scopeName(u.scope_mode,u.scope_keys)}}
                <div class="rb-hint">{{u.parent_count}} 个父体</div>
              </td>
              <td><span class="badge rb-status" :class="u.active?'success':''">{{u.active?'启用':'已停用'}}</span></td>
              <td><template v-if="u.last_login">{{bj(u.last_login).slice(0,10)}}
                <div class="rb-hint">{{bj(u.last_login).slice(11)}}</div>
              </template><span class="muted" v-else>无登录记录</span></td>
              <td>
                <div class="rb-actions">
                  <button class="btn sm" data-edit-user @click="edit(u)">编辑账号</button>
                  <button class="btn sm" data-action="reset" @click="action={user:u,kind:'reset'}">重置密码</button>
                  <button class="btn sm" data-action="toggle" :disabled="last(u)"
                          @click="action={user:u,kind:'toggle'}">{{u.active?'停用':'启用'}}</button>
                  <button class="btn sm rb-quiet" data-action="delete" :disabled="last(u)"
                          @click="action={user:u,kind:'delete'}">删除</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <StateFeedback v-else state="empty" :title="query?'找不到匹配的账号':'暂无账号'">
        <button v-if="query" @click="query=''">清空搜索</button>
      </StateFeedback>
      <Pager :page="data.page" :size="data.page_size" :total="data.total" @page="page=$event"/>
      <UserDialog v-if="editing" :user="selected" :roles="roles" :last="last(selected)"
                  :self="!!selected&&selected.username===current" @close="close" @saved="saved"/>
      <AccountAction v-else-if="action" :kind="action.kind" :user="action.user"
                     :self="action.user.username===current" @close="close" @saved="saved"/>
    </template>
  </section>
</template>
<style scoped>
.rb-actions{gap:4px;min-width:228px}
.rb-quiet:enabled:hover{color:var(--danger);background:var(--danger-tint)}
.rb-list .wrap:nth-child(1){width:19%}
.rb-list .wrap:nth-child(3){width:23%}
</style>
