<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { hasMenu } from '../api'
import Icon from './Icon.vue'

const path = location.pathname
const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'America/Los_Angeles', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
const west = ref(clock.format(new Date()))
let timer: number
onMounted(() => { timer = window.setInterval(() => { west.value = clock.format(new Date()) }, 15_000) })
onUnmounted(() => window.clearInterval(timer))
</script>

<template>
  <aside class="sidebar">
    <div class="brand">
      <b>锐</b>
      <div><strong>锐一 AI 广告工作台</strong><p>Amazon 美国站</p></div>
    </div>
    <nav aria-label="工作台导航">
      <div class="nav-label">运营</div>
      <a v-if="hasMenu('/workbench-next')" href="/workbench-next"
        :aria-current="path === '/workbench-next' ? 'page' : undefined">
        <Icon name="workspace" />运营工作台
      </a>
      <a v-if="hasMenu('/workbench')" href="/workbench">
        <Icon name="folder" />原版工作台<Icon name="upRight" :size="14" class="external" />
      </a>
      <template v-if="hasMenu('/admin/audit')">
        <div class="nav-label sep">管理员</div>
        <a href="/admin/audit" :aria-current="path === '/admin/audit' ? 'page' : undefined">
          <Icon name="shield" />数据审计与同步中心
        </a>
      </template>
    </nav>
    <footer>
      <span><Icon name="clock" :size="15" />美西时间</span>
      <strong>{{ west }}</strong>
    </footer>
  </aside>
</template>

<style scoped>
.sidebar {
  width:240px; flex:none; background:#0f172a; color:#cbd5e1; min-height:100vh; height:100dvh;
  display:flex; flex-direction:column; position:sticky; top:0; border-right:1px solid #1e293b;
}
.brand { padding:22px 19px; display:flex; gap:12px; align-items:center; border-bottom:1px solid #223046 }
.brand b { display:grid; place-items:center; background:var(--brand); border-radius:9px; width:35px; height:35px; font-size:17px; color:white }
.brand strong { font-size:15px; color:white }
.brand p { font-size:11px; color:#94a3b8 }
nav { flex:1; padding:18px 12px; overflow-y:auto }
.nav-label { padding:0 12px 8px; color:#94a3b8; font-size:11px; font-weight:600; letter-spacing:.08em }
.sep { padding-top:20px; margin-top:15px; border-top:1px solid #223046 }
a {
  display:flex; gap:10px; align-items:center; border:1px solid transparent; border-radius:8px;
  padding:10px 12px; color:inherit; font-size:13px; margin-bottom:3px;
  text-decoration:none; transition:color var(--fast), background var(--fast);
}
a:hover { color:white; background:#1e293b }
a[aria-current] { font-weight:600; background:#0d94882b; color:#5eead4; border-color:#14b8a641 }
.external { margin-left:auto }
footer { display:grid; gap:5px; padding:18px 23px; background:#0b1325; border-top:1px solid #223046 }
footer span { display:flex; align-items:center; gap:8px; font-size:12px; color:#94a3b8 }
footer strong { color:#e2e8f0; font-weight:550; letter-spacing:.03em; font-size:14px }
@media(max-width:1060px) { .sidebar { width:214px } }
@media(max-width:850px) {
  .sidebar { width:auto; min-height:0; height:auto; position:static }
  .brand { padding:12px 18px }
  .nav-label,footer,.brand p { display:none }
  nav { display:flex; overflow:auto; padding:8px; gap:4px }
  a { white-space:nowrap; margin:0; padding:7px 9px }
}
</style>
