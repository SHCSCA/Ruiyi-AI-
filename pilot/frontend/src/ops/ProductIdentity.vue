<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { can } from '../api'
import {toast} from '../motion'
import ThumbImage from './ThumbImage.vue'

const props = withDefaults(defineProps<{
  asin: string; imageAsins?: string[]; title?: string|null; finish?: string|null; subtitle?: string|null; size?:32|44
}>(), {size:44})
const emit = defineEmits<{copied:[asin:string]}>()
const styles:[RegExp,string,string][] = [
  [/拉丝镍|brushed[ _-]*nickel/i,'拉丝镍','#aaa99f'],
  [/哑光黑|matte[ _-]*black/i,'哑光黑','#28303f'],
  [/亮铬|chrome/i,'亮铬','#b7c9dc'],
  [/青铜|bronze/i,'青铜','#795037'],
  [/拉丝金|brushed[ _-]*gold/i,'拉丝金','#c8a45c'],
]
const finish = computed(() => {
  const item = styles.find(([rx]) => rx.test(props.finish || '')) ??
    styles.find(([rx]) => rx.test(props.title || ''))
  if (item) return {label:item[1],color:item[2]}
  return props.finish && /[\u4e00-\u9fff]/.test(props.finish) ? {label:props.finish,color:'var(--control)'} : null
})
const thumbnail = ref<HTMLElement>()
const popup = ref<HTMLElement>()
const failed = ref(false)
const imageIndex = ref(0)
const imageAsin = computed(() => props.imageAsins?.[imageIndex.value] || props.asin)
function nextImage() {
  close()
  if (imageIndex.value+1 < (props.imageAsins?.length ?? 0)) {
    imageIndex.value++
    zoomFailed.value=false
  } else failed.value=true
}
const zoomFailed = ref(false)
const open = ref(false)
const mounted = ref(false)
const position = ref({left:'0px',top:'0px'})
const feedback = ref('')
let timer:number
function close() {
  if (popup.value?.matches(':popover-open')) popup.value.hidePopover()
  open.value = false
  window.removeEventListener('scroll',close,true)
  window.removeEventListener('resize',close)
}
async function show() {
  if (failed.value || !thumbnail.value) return
  const box = thumbnail.value.getBoundingClientRect()
  const x = box.right + 208 > window.innerWidth ? box.left-204 : box.right+10
  position.value = {left:Math.max(6,x)+'px',top:Math.max(8,Math.min(box.top-100,window.innerHeight-274))+'px'}
  mounted.value = true
  open.value = true
  await nextTick()
  if (!open.value) return
  popup.value?.showPopover?.()
  window.addEventListener('scroll',close,true)
  window.addEventListener('resize',close)
}
async function copy() {
  clearTimeout(timer)
  try {
    await navigator.clipboard.writeText(props.asin)
    feedback.value = '已复制'
    toast('已复制 '+props.asin)
    emit('copied',props.asin)
  } catch {
    feedback.value = ''
    toast('请手动复制 '+props.asin)
  }
  timer = window.setTimeout(() => { feedback.value = '' },1500)
}
watch(() => [props.asin, ...(props.imageAsins ?? [])].join(','), () => {
  mounted.value=false
  imageIndex.value=0
  failed.value = zoomFailed.value = false
  close()
})
onBeforeUnmount(() => { close(); clearTimeout(timer) })
</script>
<template>
  <div class="identity" :class="{small:size===32}">
    <div v-if="can('matrix:read')" ref="thumbnail" class="thumb" :style="{width:size+'px',height:size+'px'}"
         @mouseenter="show" @mouseleave="close" @focus="show" @blur="close" @keydown.esc="close" :tabindex="failed?-1:0">
      <ThumbImage v-if="!failed" :key="imageAsin" :asin="imageAsin" :size="44" :alt="title||asin" @unavailable="nextImage" />
      <svg v-else width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-label="暂无商品图片">
        <rect x="3" y="4" width="18" height="16" rx="3"/><path d="M3 16l5-5 5 5 3-3 5 5"/><circle cx="15" cy="9" r="1.5"/>
      </svg>
      <i v-if="finish" :title="finish.label" :style="{background:finish.color}" />
      <div v-if="mounted" popover="manual" ref="popup" class="zoom" :style="position">
        <ThumbImage :asin="imageAsin" :size="zoomFailed?44:160" :alt="title||asin" @unavailable="zoomFailed=true" />
        <strong>{{ title||asin }}</strong>
        <span class="muted">{{ finish ? finish.label+' · ' : '' }}{{ asin }}</span>
      </div>
    </div>
    <div class="description">
      <span v-if="title && title!==asin" :title="title" class="product-name">{{ title }}</span>
      <div class="secondary">
        <button type="button" class="copy mono" title="复制 ASIN" @click.stop="copy">{{ asin }} <span aria-hidden="true" v-if="feedback" class="motion-check">✓</span><span v-else aria-hidden="true">⧉</span></button>
        <small v-if="finish">{{ finish.label }}</small>
        <small v-if="subtitle">{{ subtitle }}</small>
      </div>
    </div>
  </div>
</template>
<style scoped>
.identity,.secondary{display:flex;align-items:center;gap:8px;min-width:0;text-align:left}
.thumb{display:grid;place-items:center;position:relative;flex:none;background:var(--subtle);color:var(--muted);border:1px solid var(--line);border-radius:7px}
.thumb img{background:#fff;width:100%;height:100%;min-height:0;object-fit:contain;border-radius:6px}
.thumb i{position:absolute;bottom:-3px;right:-3px;width:12px;height:12px;border-radius:50%;border:2px solid var(--surface);outline:1px solid #0001}
.zoom{position:fixed;inset:auto;margin:0;padding:10px;width:190px;max-width:96vw;background:var(--surface);box-shadow:var(--pop);border:1px solid var(--line);border-radius:12px;pointer-events:none;color:var(--text);white-space:normal;z-index:70;transform-origin:left center}
.zoom img{display:block;height:165px;margin-bottom:7px}
.zoom strong,.product-name{font-size:12px;font-weight:650;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;white-space:normal;line-height:1.4}
.product-name{max-width:230px;color:var(--text)}
.description{min-width:0}
.secondary{flex-wrap:wrap;gap:4px 6px;font-size:11px;color:var(--muted)}
.secondary small{font-size:11px}
.copy span{display:inline-block;width:13px;text-align:center}
.copy .motion-check{color:var(--accent);font-weight:800}
.copy,.copy:enabled:hover{width:calc(10ch + 30px);font-size:11px;padding:1px 4px;min-height:19px;border:0;background:var(--canvas);color:var(--secondary);user-select:text;white-space:nowrap}
.copy:enabled:hover{color:var(--accent);background:var(--tint)}
.small .product-name{-webkit-line-clamp:1}
</style>
