<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import AlertHealthRow from './AlertHealthRow.vue'
import { reduced } from '../motion'
import { stamp,type AlertPage,type Counts,type Queue } from './model'
const props=defineProps<{
  counts:Counts
  health:AlertPage['health']
  queue:Queue
  severity:string
}>()
const emit=defineEmits<{pick:[queue:Queue,severity:string]}>()
const open=ref(false)
const panel=ref<HTMLElement>()
const highlight=ref<HTMLElement>()
const cardsElement=ref<HTMLElement>()
const unlisted=computed(()=>Math.max(0,props.counts.sync-props.health.reduce((n,row)=>n+row.count,0)))
let animation:Animation|undefined
let previousTop=0
function rememberTop(){
  if(reduced.matches)return
  const list=cardsElement.value?.parentElement?.querySelector('.report')
  if(!list)return
  previousTop=list.getBoundingClientRect().top
  animation?.cancel()
}
function slideList(){
  if(reduced.matches||!previousTop)return
  const list=cardsElement.value?.parentElement?.querySelector('.report')
  if(!list)return
  const delta=previousTop-list.getBoundingClientRect().top
  previousTop=0
  if(!delta)return
  animation=list.animate([{transform:'translateY('+delta+'px)'},{transform:'translateY(0)'}],{
    duration:open.value?220:150,easing:'cubic-bezier(.22,1,.36,1)',
  })
}
watch(()=>props.counts.sync, n=>{if(n===0)open.value=false})
async function toggle(fromCard=false){
  rememberTop()
  open.value=!open.value
  if(open.value||!props.counts.sync)void nextTick(slideList)
  if(fromCard){
    await nextTick()
    panel.value?.focus({preventScroll:true})
    if(!reduced.matches)highlight.value?.animate([{opacity:.32},{opacity:0}],{duration:640,easing:'ease-out'})
  }
}
const cards=[
  {key:'pending',label:'待处理',hint:'您负责产品当前需要查看的异常'},
  {key:'urgent',label:'紧急异常',hint:'预算消耗过快 / 异常暂停 / 零曝光'},
  {key:'sync',label:'数据待同步',hint:'相关判断已暂缓，避免误报'},
  {key:'growth',label:'起量好词',hint:'近 7 天表现突出的搜索词机会'},
] as const
type Card=typeof cards[number]['key']
function pick(key:Card){
  if(key==='sync'){toggle(true);return}
  if(key==='urgent'){emit('pick','pending',props.queue==='pending'&&props.severity==='P0'?'':'P0');return}
  emit('pick',key,'')
}
function pressed(key:Card){
  if(key==='sync')return open.value
  if(key==='urgent')return props.queue==='pending'&&props.severity==='P0'
  return props.queue===key&&(key!=='pending'||props.severity!=='P0')
}
</script>

<template>
  <div class="cards" ref="cardsElement">
    <button v-for="card in cards" :key="card.key" :class="card.key" :aria-pressed="pressed(card.key)"
            :aria-controls="card.key==='sync'?'alert-health':undefined"
            :aria-expanded="card.key==='sync'?open:undefined" @click="pick(card.key)">
      <span>{{card.label}}<small v-if="card.key==='sync'">{{open?'收起':'点击查看 ›'}}</small></span>
      <strong>{{counts[card.key].toLocaleString('zh-CN')}}</strong>
      <small v-if="card.key==='pending'&&counts.budget_rising">其中 {{counts.budget_rising}} 条花费仍在上涨</small>
      <small v-else>{{card.key==='sync'&&!counts.sync?'暂无等待补齐的数据':card.hint}}</small>
    </button>
  </div>
  <aside id="alert-health" v-if="counts.sync||open" class="health" ref="panel" tabindex="-1">
    <i ref="highlight" aria-hidden="true"/>
    <button class="head" :aria-expanded="open" aria-controls="alert-sync-details" @click="toggle()">
      <span>{{counts.sync?'有 '+counts.sync+' 项数据待同步，相关提醒已暂缓':'暂无等待补齐的数据'}}</span>
      <span>{{open?'收起说明':'展开说明'}} <Icon name="down" class="caret" :size="14"/></span>
    </button>
    <Transition name="sync-panel" @after-leave="slideList">
      <div v-if="open" id="alert-sync-details" class="explanation">
        <article v-for="(entry,index) in health" :key="index">
          <div class="cause">
            <div class="health-title">
              <h4>{{entry.title}}</h4>
              <span class="badge warning" :data-health-count="entry.count">{{entry.count.toLocaleString('zh-CN')}} 条</span>
            </div>
            <span class="muted">{{entry.reason}}</span>
            <small>{{stamp(entry.at)}}</small>
          </div>
          <div v-if="entry.targets.length" class="affected">
            <ul class="targets">
              <AlertHealthRow v-for="(target,n) in entry.targets.slice(0,3)" :key="target.asin+'-'+n" :target="target"/>
            </ul>
            <p v-if="entry.remaining" class="remaining" :data-health-remaining="entry.remaining">另有 {{entry.remaining.toLocaleString('zh-CN')}} 条</p>
          </div>
        </article>
        <p v-if="unlisted" class="other" :data-unlisted="unlisted">另有 {{unlisted.toLocaleString('zh-CN')}} 条未在上方展开。</p>
        <p v-else-if="!counts.sync">后续如有数据延迟，会在这里显示原因。</p>
      </div>
    </Transition>
  </aside>
</template>

<style scoped>
.cards{display:grid;gap:12px;grid-template-columns:repeat(4,minmax(0,1fr))}
.cards button{border-radius:11px;align-items:start;justify-content:flex-start;flex-direction:column;
 text-align:left;gap:5px;padding:15px 17px;border-color:var(--line);color:var(--text)}
.cards button:hover{border-color:var(--control)}
.cards button[aria-pressed=true]{border-color:var(--brand);background:color-mix(in srgb,var(--tint) 55%,var(--surface))}
.cards span{width:100%;display:flex;justify-content:space-between;align-items:center;font-size:13px;color:var(--muted)}
small{color:var(--muted);font-weight:400}
strong{font-size:26px;line-height:1.15;font-weight:750}
.urgent strong{color:var(--danger)}
.growth strong{color:var(--success)}
.sync strong{color:var(--warning)}
.cards .sync[aria-pressed=true]{background:var(--warning-tint);border-color:var(--warning)}
.health{position:relative;border:1px solid color-mix(in srgb,var(--warning) 30%,transparent);border-radius:10px;
 color:var(--warning);background:var(--warning-tint);overflow:hidden;outline:none}
.health>i{position:absolute;inset:0;opacity:0;background:var(--warning);pointer-events:none}
.head,.head:hover:enabled{padding:10px 14px;width:100%;justify-content:space-between;background:none;
 text-align:left;color:inherit;border:0;font-size:12.5px;outline-offset:-4px}
.head span+span{display:flex;align-items:center;gap:5px;flex:none}
.explanation{padding:0 14px 13px;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));gap:10px}
article{display:flex;flex-direction:column;min-width:0;background:var(--surface);border:1px solid var(--line);
  border-radius:8px;padding:12px 14px;overflow-wrap:anywhere;gap:10px}
.cause{min-width:0;line-height:1.6}
.health-title{display:flex;align-items:center;gap:8px;margin-bottom:4px}
.health-title .badge{flex:none}
.affected{min-width:0;border-top:1px solid var(--line);padding-top:8px;container-type:inline-size}
.targets{list-style:none;display:grid;grid-template-columns:minmax(0,1fr);gap:8px;min-width:0;padding:0}
.remaining,.other{font-size:12px;margin-top:5px}
.remaining{margin-left:38px;color:var(--muted)}
.other{grid-column:1/-1}
article small{display:block;padding-top:5px}
@media(min-width:1151px){
  article:only-child{display:grid;grid-template-columns:minmax(210px,27%) minmax(0,1fr);gap:18px;padding:15px 18px}
  article:only-child .affected{border:0;border-left:1px solid var(--line);padding:0 0 0 18px}
}
.sync-panel-enter-active,.sync-panel-leave-active{transition:opacity var(--fast),transform var(--t-panel-in) var(--ease-out);transform-origin:top}
.sync-panel-leave-active{transition-duration:var(--t-panel-out)}
.sync-panel-enter-from,.sync-panel-leave-to{opacity:0;transform:translateY(-5px) scaleY(.95)}
@media(max-width:1150px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:560px){.cards button{padding:10px}.cards span{flex-wrap:wrap}.cards button>small{display:none}}
</style>
