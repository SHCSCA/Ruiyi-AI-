<script setup lang="ts">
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
    <nav class="rb-tabs" aria-label="权限与账号管理页签">
      <a v-for="item in tabs" :key="item.id" :href="'#'+item.id"
         :aria-current="item.id===active.id?'page':undefined">{{item.label}}</a>
    </nav>
    <component :key="active.id" :is="active.component" class="rb-tab"/>
  </section>
</template>

<style scoped>
.rbac>.panel-head{margin-bottom:0}
.rb-tabs{display:flex;gap:clamp(14px,2.8vw,36px);overflow:auto;border-bottom:1px solid var(--control)}
.rb-tabs a{position:relative;padding:3px 0 12px;color:var(--muted);font-size:14px;font-weight:550;
  text-decoration:none;white-space:nowrap;outline-offset:-3px;transition:color var(--fast)}
.rb-tabs a::after{content:'';background:var(--brand);position:absolute;inset:auto 0 0;height:3px;
  transform:scaleX(0);border-radius:4px;transition:transform var(--fast)}
.rb-tabs a:hover,.rb-tabs a[aria-current]{color:var(--accent)}
.rb-tabs a[aria-current]::after{transform:scaleX(1)}
.rb-tab{animation:surface-in 160ms var(--ease)}
</style>
