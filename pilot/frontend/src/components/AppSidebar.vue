<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useAlerts } from '../alerts/store'
import { hasMenu } from '../api'
import { useOps, views, allowed, type View, type Selection } from '../ops/context'
import ProductIdentity from '../ops/ProductIdentity.vue'
import Icon from './Icon.vue'

const path = location.pathname
const ops = useOps()
const alerts=useAlerts()
const product = computed(() => ops.selection.child_asin || ops.selection.parent_asin)
const operations = computed(() => views.filter(item => allowed(item.id)))
function go(view:View, reset=false) {
  const current = ops.selection
  const next:Selection = reset&&ops.reviewing&&view==='terms'?{review:true}:{}
  if (!reset && (view === 'ads' || view === 'terms')) {
    next.parent_asin = current.parent_asin
    next.child_asin = current.child_asin
    if (view === 'terms' && current.group_id && !current.review) Object.assign(next, current, {
      day:undefined,termFocus:undefined,fromIncident:undefined,fromReview:undefined,sceneRange:undefined,
    })
  }
  if (ops.ready) ops.navigate(view,next)
}
const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'America/Los_Angeles', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
const west = ref(clock.format(new Date(Date.now()+ops.elapsed)))
let timer: number
onMounted(() => { timer = window.setInterval(() => { west.value = clock.format(new Date(Date.now()+ops.elapsed)) }, 15_000) })
onUnmounted(() => window.clearInterval(timer))
</script>

<template>
  <aside class="sidebar">
    <div class="brand">
      <b>锐</b>
      <div><strong>锐一 AI 广告工作台</strong><p>Amazon 美国站</p></div>
    </div>
    <nav aria-label="工作台导航">
      <div class="nav-label">核心运营工作台</div>
      <template v-if="path==='/workbench-next' && hasMenu(path)">
        <a v-for="item in operations.filter(x=>!['ads','terms'].includes(x.id))" :key="item.id"
           :aria-current="ops.view===item.id?'page':undefined" :href="'#'+item.id" @click.prevent="go(item.id)">
          {{ item.name }}
          <span v-if="item.id==='alerts'&&alerts.badge" class="alert-count">{{alerts.badge}}</span>
          <span v-else-if="item.tag" class="nav-tag">{{ item.tag }}</span>
        </a>
        <section class="sub" v-if="allowed('ads') || allowed('terms')">
          <div class="sub-title">产品广告深潜
            <button v-if="product" class="clear" title="清除商品范围" @click="go(ops.view,true)">清除</button>
            <span v-else>全部授权</span>
          </div>
          <div v-if="product && ops.ready" class="product">
            <ProductIdentity :asin="product" :size="32" />
          </div>
          <a v-for="item in operations.filter(x=>['ads','terms'].includes(x.id))" :key="item.id"
             :aria-current="ops.view===item.id?'page':undefined" :href="'#'+item.id" @click.prevent="go(item.id)">
            {{ item.name }}<span class="nav-tag">{{ item.tag }}</span>
          </a>
        </section>
      </template>
      <a v-else-if="hasMenu('/workbench-next')" href="/workbench-next"
        :aria-current="path === '/workbench-next' ? 'page' : undefined">
        <Icon name="workspace" />运营工作台
      </a>
      <a v-if="hasMenu('/workbench')" href="/workbench">
        <Icon name="folder" />原版工作台<Icon name="upRight" :size="14" class="external" />
      </a>
      <template v-if="hasMenu('/admin/audit') || hasMenu('/admin/rbac')">
        <div class="nav-label sep">管理员</div>
        <a v-if="hasMenu('/admin/audit')" href="/admin/audit" :aria-current="path === '/admin/audit' ? 'page' : undefined">
          <Icon name="shield" />数据审计与同步中心
        </a>
        <a v-if="hasMenu('/admin/rbac')" href="/admin/rbac" :aria-current="path === '/admin/rbac' ? 'page' : undefined">
          <Icon name="user" />权限与账号管理（RBAC）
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
.alert-count{margin-left:auto;color:white;background:#be123c;min-width:18px;text-align:center;font-size:11px;
  font-variant-numeric:tabular-nums;padding:0 5px;border-radius:999px;font-weight:700}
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
.nav-tag,.sub-title span { font-size:10px; font-weight:550; color:#a5b4fc; background:#29334b; padding:1px 6px; margin-left:auto; border-radius:5px }
a[aria-current] .nav-tag { background:#134e4a; color:#99f6e4 }
.sub { padding:3px 0 4px 11px; border-left:1px solid #334155; margin:6px 0 12px 8px }
.sub-title { display:flex; align-items:center; color:#94a3b8; font-size:11px; padding:7px 10px }
.clear,.clear:hover:enabled { margin-left:auto; min-height:20px; padding:0 6px; font-size:11px; color:#5eead4; background:#134e4a; border:none }
.product { padding:8px; background:#1e293b; border-radius:7px; margin:3px 0 8px; --text:#e2e8f0; --secondary:#e2e8f0; --canvas:#334155; --muted:#cbd5e1 }
footer { display:grid; gap:5px; padding:18px 23px; background:#0b1325; border-top:1px solid #223046 }
footer span { display:flex; align-items:center; gap:8px; font-size:12px; color:#94a3b8 }
footer strong { color:#e2e8f0; font-weight:550; letter-spacing:.03em; font-size:14px }
@media(max-width:1060px) { .sidebar { width:214px } }
@media(max-width:850px) {
  .sidebar { width:auto; min-height:0; height:auto; position:static }
  .brand { padding:12px 18px }
  .nav-label,footer,.brand p,.nav-tag,.sub-title,.product { display:none }
  .sub { display:contents }
  nav { display:flex; overflow:auto; padding:8px; gap:4px }
  a { white-space:nowrap; margin:0; padding:7px 9px }
}
</style>
