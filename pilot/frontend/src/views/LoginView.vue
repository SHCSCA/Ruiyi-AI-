<script setup lang="ts">
import { ref } from 'vue'
import { acceptSession, api, destination, type Session } from '../api'
import Icon from '../components/Icon.vue'

const username = ref('')
const password = ref('')
const revealed = ref(false)
const busy = ref(false)
const problem = ref('')
const changed = new URLSearchParams(location.search).get('password') === 'changed'

async function login() {
  if (busy.value || !username.value.trim() || !password.value) return
  busy.value = true
  problem.value = ''
  try {
    const data = await api<Session>('/api/v2/auth/login', {
      method: 'POST', body: JSON.stringify({ username: username.value.trim(), password: password.value }),
    })
    acceptSession(data)
    password.value = ''
    location.replace(destination())
  } catch (error) {
    revealed.value = false
    problem.value = error instanceof Error ? error.message : '登录未成功，请稍后重试。'
    busy.value = false
  }
}
</script>

<template>
  <main class="login">
    <div class="texture" aria-hidden="true"></div>
    <form class="login-card" aria-labelledby="login-title" @submit.prevent="login">
      <header>
        <div class="mark">锐</div>
        <div>
          <h1 id="login-title">锐一 AI 广告工作台</h1>
          <p>GOTONOVO-US · Amazon 美国站</p>
        </div>
      </header>
      <div v-if="changed" class="notice success" role="status">密码已修改，请使用新密码登录。</div>
      <label class="field" for="login-user">
        <span>登录账号</span>
        <input v-model.trim="username" id="login-user" name="username" autocomplete="username" required
          placeholder="请输入账号" autocapitalize="none" spellcheck="false" autofocus />
      </label>
      <div class="field">
        <label for="login-password">登录密码</label>
        <div class="password">
          <input v-model="password" id="login-password" :type="revealed ? 'text' : 'password'" name="password"
            autocomplete="current-password" placeholder="请输入密码" required />
          <button type="button" class="toggle" :aria-label="revealed ? '隐藏密码' : '显示密码'"
            :aria-pressed="revealed" @click="revealed = !revealed">
            <Icon :name="revealed ? 'eyeOff' : 'eye'" :size="19" />
          </button>
        </div>
      </div>
      <p v-if="problem" class="notice danger" role="alert">{{ problem }}</p>
      <button type="submit" class="btn primary submit" :disabled="busy || !username.trim() || !password">
        {{ busy ? '正在登录…' : '登录工作台' }}<Icon v-if="!busy" name="arrow" />
      </button>
    </form>
  </main>
</template>

<style scoped>
.login {
  display:grid; place-items:center; padding:28px 20px; min-height:100dvh;
  position:relative; isolation:isolate;
  background:radial-gradient(ellipse at 12% 0%, #19364b 0, transparent 60%),
    radial-gradient(ellipse at 100% 95%, #063f42 0, transparent 48%), #0f172a;
}
.texture {
  position:absolute; inset:0; z-index:-1; opacity:.18;
  background:radial-gradient(circle,#91c5ce .9px,transparent 1px) 0 0 / 23px 23px;
  mask-image:linear-gradient(130deg,#000 0%,transparent 47%,transparent 53%,#000 100%);
}
.login-card {
  width:min(420px,100%); padding:clamp(22px,4vw,36px); display:grid; gap:19px;
  border-radius:18px; border:1px solid var(--line); background:var(--surface);
  box-shadow:0 26px 84px rgb(2 6 23 / 40%); animation:surface-in 180ms var(--ease);
}
header { display:flex; align-items:center; gap:14px; padding-bottom:20px; border-bottom:1px solid var(--line) }
h1 { font-size:20px; font-weight:700; letter-spacing:.02em }
header p { color:var(--muted); font-size:12px; margin-top:3px }
.mark {
  width:46px; height:46px; flex-shrink:0; border-radius:13px; display:grid; place-items:center;
  color:#fff; font-size:22px; font-weight:700; background:linear-gradient(135deg,#0d9488,#0f766e);
}
.field { gap:7px; font-size:13px }
.field input { width:100%; height:43px }
.password { position:relative }
.password input#login-password { padding-right:44px }
.toggle {
  position:absolute; top:50%; right:5px; translate:0 -50%; width:34px;
  border:none; color:var(--muted); padding:0;
}
.submit { min-height:44px; font-size:14px; margin-top:5px; gap:9px }
</style>
