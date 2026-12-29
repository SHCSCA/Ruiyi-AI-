<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { api, session } from '../api'
import Icon from './Icon.vue'
import DateBar from '../ops/DateBar.vue'
import { useOps } from '../ops/context'
import { pacific } from '../reviews'
import UnsavedPrompt from '../products/UnsavedPrompt.vue'
import {useEditGuard} from '../products/useEditGuard'
const ops = useOps()
const operations = ['/workbench-next','/workbench'].includes(location.pathname)
const clockTip=ref('')
function updateTip(){
  clockTip.value='当前美西时间 '+pacific(new Date(Date.now()+ops.elapsed).toISOString())+' · 数据发布时间 '+pacific(ops.context.published_at)
}

const roles: Record<string, string> = { admin: '超级管理员', operator: '广告运营', viewer: '只读访客' }
const user = computed(() => session.value?.user)
const menu = ref<HTMLElement>()
const opener = ref<HTMLButtonElement>()
const menuOpen = ref(false)
const form = ref<HTMLDialogElement>()
const current = ref('')
const next = ref('')
const repeat = ref('')
const problem = ref('')
const pending = ref(false)
const {asking,guard,keep,discard}=useEditGuard(()=>!!(current.value||next.value||repeat.value),()=>pending.value)
function dismiss(){guard(()=>form.value?.close())}

function outside(event: Event) {
  if (!pending.value && !menu.value?.contains(event.target as Node)) menuOpen.value = false
}
function closeMenu() {
  if (pending.value) return
  menuOpen.value = false
  opener.value?.focus()
}
function clear() {
  current.value = next.value = repeat.value = problem.value = ''
}
async function edit() {
  closeMenu()
  clear()
  await nextTick()
  form.value?.showModal()
}
async function finish(action: 'password' | 'logout') {
  if (pending.value) return
  problem.value = ''
  const changing = action === 'password'
  if (changing) {
    if (next.value !== repeat.value) { problem.value = '两次新密码不一致。'; return }
    if (!next.value.trim() || next.value === current.value ||
        next.value.trim().toLowerCase() === user.value?.username.toLowerCase()) {
      problem.value = '请使用不同于账号和当前密码的新密码。'
      return
    }
  }
  pending.value = true
  try {
    await api('/api/v2/auth/' + action, changing
      ? { method: 'PUT', body: JSON.stringify({ current_password: current.value, new_password: next.value }) }
      : { method: 'POST' })
    clear()
    session.value = null
    location.replace(changing ? '/login?password=changed' : '/login')
  } catch (error) {
    problem.value = error instanceof Error ? error.message : '操作未完成，请稍后重试。'
    pending.value = false
  }
}
onMounted(() => {
  document.addEventListener('pointerdown', outside)
  document.addEventListener('focusin', outside)
})
onUnmounted(() => {
  document.removeEventListener('pointerdown', outside)
  document.removeEventListener('focusin', outside)
})
</script>

<template>
  <header v-if="user" class="app-header" :class="{operations}">
    <div class="store">GOTONOVO-US <span class="badge">美国站</span>
      <template v-if="operations && ops.ready">
        <span class="fresh" tabindex="0" :title="clockTip" @mouseenter="updateTip" @focus="updateTip">数据更新至 {{ pacific(ops.context.published_at).slice(5,16) }}</span>
      </template>
    </div>
    <div ref="menu" class="account" @keydown.esc.stop="closeMenu">
      <button ref="opener" class="account-button" :aria-expanded="menuOpen" aria-controls="account-menu"
        @click="menuOpen = !menuOpen">
        <span class="avatar">{{ user.username.slice(0, 1).toUpperCase() }}</span>
        <span class="username">{{ user.username }}</span>
        <Icon class="caret" name="down" :size="15" />
      </button>
      <Transition name="anchor">
      <div v-if="menuOpen" id="account-menu" class="account-menu">
        <div class="role">{{ user.role_name || (Object.hasOwn(roles,user.role) ? roles[user.role] : '自定义角色') }}</div>
        <button type="button" :disabled="pending" @click="edit"><Icon name="lock" />修改密码</button>
        <button type="button" :disabled="pending" @click="finish('logout')">
          <Icon name="logout" />{{ pending ? '退出中…' : '退出登录' }}
        </button>
        <p v-if="problem" class="notice danger" role="alert">{{ problem }}</p>
      </div>
      </Transition>
    </div>
    <DateBar v-if="operations && ops.ready" />
  </header>
  <dialog ref="form" aria-labelledby="password-title" @cancel.prevent="dismiss" @close="clear">
    <form class="stack" @submit.prevent="finish('password')">
      <div class="panel-head">
        <h2 id="password-title">修改密码</h2>
        <button type="button" class="btn ghost sm" aria-label="关闭" :disabled="pending" @click="dismiss">
          <Icon name="x" />
        </button>
      </div>
      <label class="field">当前密码
        <input v-model="current" type="password" required autocomplete="current-password" autofocus />
      </label>
      <label class="field">新密码
        <input v-model="next" type="password" required minlength="12" maxlength="128" autocomplete="new-password"
          placeholder="12 至 128 个字符" />
      </label>
      <label class="field">再次输入新密码
        <input v-model="repeat" type="password" required minlength="12" maxlength="128" autocomplete="new-password" />
      </label>
      <p class="muted">保存后需重新登录。首次使用请尽快修改初始密码。</p>
      <p v-if="problem" class="notice danger" role="alert">{{ problem }}</p>
      <div class="toolbar actions">
        <button type="button" :disabled="pending" @click="dismiss">取消</button>
        <button type="submit" class="btn primary" :disabled="pending">{{ pending ? '正在保存…' : '保存密码' }}</button>
      </div>
    </form>
    <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
  </dialog>
</template>

<style scoped>
.app-header {
  position:sticky; top:0; z-index:10; display:flex; justify-content:space-between; align-items:center;
  min-height:64px; gap:10px; padding:0 var(--gutter); border-bottom:1px solid var(--line); background:var(--surface);
}
.store { font-weight:650; color:var(--secondary); display:flex; align-items:center; gap:11px }
.store span { font-size:11px; font-weight:500 }
.operations { flex-wrap:wrap; padding-block:9px; z-index:20; gap:7px 10px }
.operations .store { flex-wrap:wrap; min-width:0; gap:5px 10px }
.fresh { display:inline-flex; align-items:center; gap:6px; font-size:12px; font-weight:500; color:var(--muted) }
.store .fresh { padding:3px 9px; color:var(--accent); background:var(--tint); border-radius:6px }
.fresh::before { content:''; width:6px; height:6px; background:var(--brand); border-radius:99px }
.account { position:relative; min-width:0; z-index:3 }
.account-button { gap:9px; border:none; background:none; padding:5px 8px }
.username { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; max-width:14ch }
.avatar {
  width:29px; height:29px; display:grid; place-items:center;
  background:var(--tint); color:var(--accent); border:1px solid var(--aqua); border-radius:50%; flex:none;
}
.account-menu {
  position:absolute; top:calc(100% + 6px); right:0; width:198px;
  border:1px solid var(--line); border-radius:12px; box-shadow:var(--pop);
  padding:6px; background:var(--surface); transform-origin:top right;
}
.role { padding:7px 11px 10px; font-size:12px; color:var(--muted); overflow-wrap:anywhere; border-bottom:1px solid var(--line); margin-bottom:4px }
.account-menu button { justify-content:flex-start; border:none; width:100%; gap:12px; padding:10px }
.actions { justify-content:flex-end }
@media (max-width:500px) { .store .badge { display:none }.operations .store{flex:1}.username{max-width:7ch} }
</style>
