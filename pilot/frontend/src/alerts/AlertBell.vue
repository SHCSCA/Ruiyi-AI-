<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useAlerts } from './store'
import { levels, tones } from './model'
import { showIncident, openCenter, openPreferences } from './overlay'

const alerts=useAlerts()
const open=ref(false)
const trigger=ref<HTMLButtonElement>()
const root=ref<HTMLElement>()
const counts=computed(()=>alerts.summary?.counts)
const items=computed(()=>alerts.summary?.items.filter(x=>x.status==='pending'&&x.severity!=='OPP').slice(0,5)??[])
function outside(e:Event){
  if(!root.value?.contains(e.target as Node))close()
}
function close(focus=false){
  document.removeEventListener('pointerdown',outside,true)
  document.removeEventListener('focusin',outside,true)
  open.value=false
  if(focus)trigger.value?.focus()
}
function toggle(){
  if(open.value){close();return}
  open.value=true
  document.addEventListener('pointerdown',outside,true)
  document.addEventListener('focusin',outside,true)
}
watch(()=>alerts.read,value=>{if(!value)close()})
onBeforeUnmount(()=>close())
</script>

<template>
  <div v-if="alerts.read&&counts" ref="root" class="bell-wrap" @keydown.esc.stop="close(true)">
    <button ref="trigger" type="button" class="bell" aria-label="查看待处理预警" :aria-expanded="open" @click="toggle">
      <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85"
           stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M13.73 21a2 2 0 0 1-3.46 0"/>
      </svg>
      <span class="dot" v-if="alerts.badge">{{alerts.badge}}</span>
    </button>
    <Transition name="anchor">
      <section v-if="open" class="panel">
        <header>
          <strong>待处理异常</strong>
          <span class="muted">紧急 {{counts.urgent}} · 一般 {{counts.pending-counts.urgent}}</span>
          <button class="btn ghost sm" @click="close(true);openPreferences()">提醒偏好</button>
        </header>
        <button v-for="item in items" :key="item.public_id" class="row"
                @click="close(true);showIncident(item.public_id)">
          <span class="badge" :class="tones[item.severity]">{{levels[item.severity]}}</span>
          <span><strong>{{item.product}} · {{item.object}}</strong><small>{{item.title}}</small></span>
        </button>
        <p v-if="!items.length" class="muted">{{counts.pending?'请进入预警中心查看详情。':'暂无待处理异常。'}}</p>
        <footer><span class="muted">按您的产品权限自动过滤</span>
          <button class="btn ghost sm" @click="close();openCenter()">查看全部 ›</button>
        </footer>
      </section>
    </Transition>
  </div>
</template>

<style scoped>
.bell-wrap{margin-left:auto;position:relative;z-index:4}
.bell{position:relative;width:36px;padding:0;border-color:transparent;border-radius:9px}
.bell[aria-expanded=true]{background:var(--subtle);border-color:var(--line)}
.dot{position:absolute;right:-4px;top:-3px;min-width:19px;line-height:15px;padding:0 4px;border-radius:30px;
 border:2px solid var(--surface);background:#be123c;color:white;font-weight:700;font-size:10px}
.panel{position:absolute;right:-42px;top:calc(100% + 6px);width:min(375px,calc(100vw - 34px));
 padding:0;max-height:72vh;overflow:auto}
header,footer,.row{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 14px}
.row{width:100%;border:0;border-radius:0;border-top:1px solid var(--line);text-align:left;justify-content:start;align-items:start}
.row .badge{flex:none}
.row span:last-child{min-width:0}
strong,small{display:block;text-overflow:ellipsis;white-space:nowrap;overflow:hidden}
small{color:var(--muted);margin-top:4px}
footer{border-top:1px solid var(--line);padding-block:6px}
p{padding:14px}
@media(max-width:970px){.panel{position:fixed;top:70px;right:14px}}
</style>
