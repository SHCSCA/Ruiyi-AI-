<script setup lang="ts">
import {vSlide} from '../motion'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import UsersTab from './UsersTab.vue'
import RolesTab from './RolesTab.vue'
import AuditTab from './AuditTab.vue'
import './rbac.css'

const tabs=[
  {id:'users',label:'账号与数据范围',component:UsersTab},
  {id:'roles',label:'角色与权限矩阵',component:RolesTab},
  {id:'logs',label:'权限变更与 403 拦截日志',component:AuditTab},
]
const hash=ref(location.hash.slice(1))
const active=computed(()=>tabs.find(tab=>tab.id===hash.value)??tabs[0])
function navigate() {
  if(location.hash==='#main')return
  hash.value=location.hash.slice(1)
  window.scrollTo({top:0})
}
onMounted(()=>window.addEventListener('hashchange',navigate))
onUnmounted(()=>window.removeEventListener('hashchange',navigate))
</script>

<template>
  <section class="rbac stack" aria-labelledby="rbac-title">
    <div class="panel-head">
      <h1 id="rbac-title">权限与账号管理（RBAC）</h1>
      <span class="badge success">管理员专属</span>
    </div>
    <nav v-slide class="rb-tabs slide-track slide-tabs" aria-label="权限与账号管理页签">
      <a v-for="item in tabs" :key="item.id" :href="'#'+item.id"
         :aria-current="item.id===active.id?'page':undefined">{{item.label}}</a>
    </nav>
    <component :key="active.id" :is="active.component" class="rb-tab"/>
  </section>
</template>

<style scoped>
.rbac>.panel-head{margin-bottom:0}
.rb-tab{animation:surface-in 140ms var(--ease-out)}
</style>
