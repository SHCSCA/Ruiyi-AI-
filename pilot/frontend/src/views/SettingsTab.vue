<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, ApiError, can } from '../api'
import StateFeedback from '../components/StateFeedback.vue'

type Provider = 'deepseek' | 'openai'
interface ProviderInfo {
  provider: Provider
  base_url: string
  model: string
  configured: boolean
  revision: number
  updated_at: string | null
}
interface Thresholds {
  click_waste: number
  aba_protect: number
  accidental_orders_lt: number
  scale_acos_max: string | number
}
interface Settings {
  active: string
  revision: number
  thresholds: Thresholds
  key_storage_ready: boolean
  providers: ProviderInfo[]
  approved: Record<Provider, string[]>
}

const endpoint = '/api/v2/admin/audit/settings'
const state = ref<Settings>()
const provider = ref<Provider>('deepseek')
const editing = ref<ProviderInfo>()
const thresholds = ref<Thresholds>()
const secret = ref('')
const pending = ref('')
const failure = ref('')
const message = ref('')
const success = ref(false)
const aborted = new AbortController()
const fields: { key: keyof Thresholds; title: string; help: string }[] = [
  { key: 'click_waste', title: '无单点击预警', help: '关注无成交的搜索词，按点击次数判断。' },
  { key: 'aba_protect', title: 'ABA 保护排名', help: '用于识别需要保留观察的高排名词。' },
  { key: 'accidental_orders_lt', title: '偶发订单上限（不含）', help: '订单数低于此值时标记为偶发。' },
  { key: 'scale_acos_max', title: '扩量 ACOS 上限（%）', help: '按百分数填写，保留两位小数。' },
]
const current = computed(() => state.value?.providers.find(item => item.provider === provider.value))
const changed = computed(() => current.value?.base_url !== editing.value?.base_url ||
  current.value?.model !== editing.value?.model || Boolean(secret.value))
const notice = (text: string, ok = false) => { message.value = text; success.value = ok }
function choose(value: Provider) {
  provider.value = value
  editing.value = current.value && { ...current.value }
  secret.value = ''
  notice('')
}
function resetThresholds() {
  if (state.value) thresholds.value = { ...state.value.thresholds }
}
function explain(error: unknown) {
  if (error instanceof ApiError && error.status === 409) return '配置与当前版本不一致。请重新载入后核对。'
  return error instanceof Error ? error.message : '操作未完成，请稍后再试。'
}
async function load() {
  if (pending.value || !can('model:config')) return
  pending.value = 'load'
  failure.value = ''
  try {
    const data = await api<Settings>(endpoint, { signal: aborted.signal })
    state.value = data
    thresholds.value = { ...data.thresholds }
    choose(data.active === 'openai' ? 'openai' : 'deepseek')
  } catch (error) {
    failure.value = explain(error)
  } finally { pending.value = '' }
}
async function save(kind: 'model' | 'rules') {
  const model = editing.value
  const before = state.value
  if (pending.value || !before || !model || !thresholds.value) return
  pending.value = kind
  notice('')
  const body = kind === 'model'
    ? { provider: model.provider, model: model.model.trim(), base_url: model.base_url, secret: secret.value,
        model_revision: model.revision, revision: before.revision }
    : { thresholds: thresholds.value, revision: before.revision }
  try {
    state.value = await api<Settings>(endpoint, { method: 'PUT', body: JSON.stringify(body) })
    if (kind === 'model') choose(provider.value)
    else thresholds.value = { ...state.value.thresholds }
    notice(kind === 'model' ? '供应方已保存并设为当前配置。' : '业务阈值已保存。', true)
  } catch (error) {
    notice(explain(error))
  } finally {
    if (kind === 'model') secret.value = ''
    pending.value = ''
  }
}
async function check() {
  if (!editing.value || pending.value || changed.value) return
  pending.value = 'check'
  notice('')
  const notes: Record<string, string> = {
    available: '连接成功，模型在供应方目录中。',
    model_not_listed: '接口已响应，未在返回的目录中找到这个模型。',
    denied: '供应方拒绝访问，请检查密钥和权限。',
    unavailable: '无法连接模型服务，请稍后检查网络和供应方状态。',
    unexpected_response: '供应方响应格式与预期不符。',
  }
  try {
    const data = await api<{ status: string }>(endpoint + '/check', {
      method: 'POST', body: JSON.stringify({ provider: provider.value, revision: editing.value.revision }),
    })
    notice(notes[data.status] ?? '未能核实结果。', data.status === 'available')
  } catch (error) { notice(explain(error)) }
  finally { pending.value = '' }
}
onMounted(load)
onUnmounted(() => { aborted.abort(); secret.value = '' })
</script>

<template>
  <StateFeedback v-if="!can('model:config')" state="forbidden" message="此账号没有规则与模型配置权限。" />
  <StateFeedback v-else-if="failure" state="error" :message="failure" @retry="load" />
  <StateFeedback v-else-if="!state || !editing || !thresholds" state="loading" />
  <div v-else class="stack">
    <div v-if="message" class="notice toolbar" :class="success ? 'success' : 'warning'" role="status">
      {{ message }}
      <button v-if="!success" class="btn sm" :disabled="!!pending" @click="load">重新载入配置</button>
    </div>
    <div class="settings">
      <form class="panel stack" @submit.prevent="save('model')">
        <div class="panel-head">
          <h3>模型供应方</h3>
          <span class="badge" :class="editing.configured ? 'success' : 'warning'">
            {{ editing.configured ? '密钥已保存' : '待配置密钥' }}
          </span>
        </div>
        <div class="provider" role="group" aria-label="供应方">
          <button v-for="p in state.providers" :key="p.provider" type="button"
                  :disabled="!!pending" :aria-pressed="provider === p.provider" @click="choose(p.provider)">
            {{ p.provider === 'deepseek' ? 'DeepSeek' : 'OpenAI 兼容' }}
            <small v-if="state.active === p.provider">当前</small>
          </button>
        </div>
        <label class="field">服务地址
          <select v-model="editing.base_url" :disabled="!!pending" required>
            <option v-for="url in state.approved[provider]" :key="url" :value="url">{{ url }}</option>
          </select>
        </label>
        <label class="field">模型名称
          <input v-model="editing.model" required maxlength="127" spellcheck="false" :disabled="!!pending"/>
        </label>
        <label class="field">API 密钥
          <input v-model="secret" type="password" autocomplete="new-password" maxlength="512"
                 :disabled="!!pending || !state.key_storage_ready" minlength="8"
                 :required="!editing.configured || current?.base_url !== editing.base_url"
                 :placeholder="editing.configured ? '留空沿用原密钥，变更地址时需重新填写' : '加密保存，提交后不再显示'"/>
        </label>
        <div v-if="!state.key_storage_ready" class="notice warning">
          当前主机未配置加密存储，模型修改已锁定，业务阈值仍可保存。
        </div>
        <div class="toolbar">
          <button type="submit" class="btn primary" :disabled="!!pending || !state.key_storage_ready">
            {{ pending === 'model' ? '正在保存…' : '保存并启用' }}
          </button>
          <button type="button" class="btn" @click="check"
                  :disabled="!!pending || !state.key_storage_ready || !editing.configured || changed">
            {{ pending === 'check' ? '正在检查…' : '测试连接' }}
          </button>
        </div>
        <small class="muted">仅访问已保存地址的模型目录，每分钟限一次，不传业务数据。</small>
      </form>
      <form class="panel stack" @submit.prevent="save('rules')">
        <div class="panel-head">
          <h3>搜索词业务阈值</h3><span class="badge info">{{ state.revision ? '已保存' : '系统默认' }}</span>
        </div>
        <label v-for="item in fields" :key="item.key" class="field">
          {{ item.title }}
          <input v-model.number="thresholds[item.key]" type="number" required :disabled="!!pending"
                 :min="item.key === 'scale_acos_max' ? 0 : 1"
                 :max="item.key === 'scale_acos_max' ? 9999.99 : 2147483647"
                 :step="item.key === 'scale_acos_max' ? 0.01 : 1"/>
          <small class="muted">{{ item.help }}</small>
        </label>
        <div class="toolbar">
          <button type="submit" class="btn primary" :disabled="!!pending">
            {{ pending === 'rules' ? '正在保存…' : '保存业务阈值' }}
          </button>
          <button type="button" class="btn ghost" :disabled="!!pending" @click="resetThresholds">撤销修改</button>
        </div>
      </form>
    </div>
  </div>
</template>

<style scoped>
.settings { display:grid; grid-template-columns:repeat(auto-fit, minmax(min(100%, 350px), 1fr)); gap:18px; align-items:start; }
.provider { display:flex; gap:8px; flex-wrap:wrap; }
.provider [aria-pressed="true"] { background:#f0fdfa; color:#0f766e; border-color:#5eead4; }
.provider small { margin-inline-start:6px; opacity:.8; }
.field small { font-weight:400; }
.field select, .field input { max-width:100%; min-width:0; }
</style>
