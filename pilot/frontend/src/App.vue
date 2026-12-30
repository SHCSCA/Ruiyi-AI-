<script setup lang="ts">
import { defineAsyncComponent, h, onMounted, onUnmounted, ref, watch } from 'vue'
import { incidentOverlay } from './alerts/overlay'
import { startAlerts, stopAlerts, useAlerts } from './alerts/store'
import { signInPath, api, acceptSession, ApiError, can, destination, hasMenu, session, type Session } from './api'
import ToastHost from './components/ToastHost.vue'
import LoginView from './views/LoginView.vue'
import AppHeader from './components/AppHeader.vue'
import AppSidebar from './components/AppSidebar.vue'
import StateFeedback from './components/StateFeedback.vue'
import Workspace from './ops/Workspace.vue'
import AuditView from './views/AuditView.vue'

const AlertPreferences=defineAsyncComponent(()=>import('./alerts/AlertPreferences.vue'))
const alerts=useAlerts()
watch(()=>alerts.read,canRead=>{if(!canRead)incidentOverlay.preferences=false})
const path = location.pathname
const audit = path === '/admin/audit'
const rbac = path === '/admin/rbac'
const RbacManageView = defineAsyncComponent({
  loader: () => import('./rbac/RbacManageView.vue'),
  loadingComponent: () => h(StateFeedback, {state:'loading'}),
  errorComponent: () => h(StateFeedback, {state:'error', message:'页面资源未就绪。', onRetry:()=>location.reload()}),
})
const showLogin = ref(false)
const problem = ref('')
const forbidden = ref(false)
const busy = ref(true)

async function start() {
  busy.value = true
  problem.value = ''
  forbidden.value = false
  try {
    const data = await api<Session>('/api/v2/auth/me')
    acceptSession(data)
    if (path === '/login') { location.replace(destination()); return }
    startAlerts()
    document.title = (audit ? '数据审计与同步中心' : rbac ? '权限与账号管理' : '运营工作台') + ' · 锐一 AI'
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      if (path !== '/login') { location.replace(signInPath()); return }
      document.title = '登录 · 锐一 AI 广告工作台'
      showLogin.value = true
    } else {
      forbidden.value = error instanceof ApiError && error.status === 403
      problem.value = error instanceof Error ? error.message : '暂时无法核实账号状态。'
    }
  } finally {
    busy.value = false
  }
}

function restore(event: PageTransitionEvent) {
  if (event.persisted) location.reload()
}
onMounted(() => {
  window.addEventListener('pageshow', restore)
  void start()
})
onUnmounted(() => { stopAlerts(); window.removeEventListener('pageshow', restore) })
</script>

<template>
  <main v-if="busy || problem" class="auth-state">
    <StateFeedback v-if="busy" state="loading" title="正在核实账号" />
    <StateFeedback v-else :state="forbidden ? 'forbidden' : 'error'" :message="problem" @retry="start" />
  </main>
  <LoginView v-else-if="showLogin" />
  <div v-else-if="session" class="shell">
    <a class="skip" href="#main">跳至正文</a>
    <AppSidebar />
    <div class="page">
      <AppHeader />
      <main id="main" tabindex="-1">
        <AuditView v-if="audit && hasMenu(path) && can('audit:read')" />
        <RbacManageView v-else-if="rbac && hasMenu(path) && can('rbac:manage') && session.user.role==='admin'" />
        <StateFeedback v-else-if="audit || rbac || !hasMenu(path)" state="forbidden" title="403 · 无权访问此页面"
          :message="audit ? '当前账号缺少管理员审计权限。' : rbac ? '当前账号没有管理账号与权限的授权。' : '请使用已获授权的账号访问。'">
          <a v-if="(audit || rbac) && hasMenu('/workbench-next')" class="btn" href="/workbench-next">返回运营工作台</a>
        </StateFeedback>
        <Workspace v-else />
      </main>
    </div>
  </div>
  <AlertPreferences v-if="session&&alerts.read&&incidentOverlay.preferences" @closed="incidentOverlay.preferences=false"/>
  <ToastHost />
</template>

<style scoped>
.auth-state { width:min(440px,92vw); min-height:100dvh; display:grid; align-content:center; margin:auto }
.shell { --gutter:clamp(16px,2.2vw,36px); display:flex; min-height:100vh }
.page { flex:1; min-width:0 }
#main { padding:24px var(--gutter) 56px; max-width:1780px; margin:auto; outline:none }
.skip { position:fixed; top:-100px; left:12px; background:var(--surface); z-index:20; padding:10px }
.skip:focus { top:12px }
@media (max-width:850px) { .shell { display:block } }
</style>
