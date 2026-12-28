<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

const props = defineProps<{ values: string[]; disabled?: boolean }>()
const value = defineModel<string>({ required: true })
const query = ref('')
const open = ref(false)
const index = ref(0)
const box = ref<HTMLElement>()
const matches = computed(() => {
  const term = query.value.trim().toUpperCase()
  return props.values.filter(asin => asin.includes(term))
})
function pick(asin: string | undefined) {
  if (asin) value.value = asin
  open.value = false
  query.value = ''
}
function show() { open.value = true; index.value = 0 }
async function step(delta: number) {
  if (!open.value) { show(); return }
  index.value = Math.max(0, Math.min(matches.value.length - 1, index.value + delta))
  await nextTick()
  document.getElementById('review-option-' + index.value)?.scrollIntoView({ block: 'nearest' })
}
function blur(event: FocusEvent) {
  if (!box.value?.contains(event.relatedTarget as Node | null)) pick(undefined)
}
watch(() => props.values, () => pick(undefined))
</script>

<template>
  <div ref="box" class="picker field" @focusout="blur">
    <label for="review-asin">商品 ASIN</label>
    <input id="review-asin" autocomplete="off" role="combobox" aria-autocomplete="list"
      :aria-expanded="open" aria-controls="review-results"
      :aria-activedescendant="open && matches.length ? 'review-option-' + index : undefined"
      :value="open ? query : value" :placeholder="value || '输入或选择 ASIN'" :disabled="disabled"
      @focus="show" @click="!open && show()"
      @input="value = ''; query = ($event.target as HTMLInputElement).value; show()"
      @keydown.down.prevent="step(1)" @keydown.up.prevent="step(-1)"
      @keydown.enter.prevent="open && pick(matches[index])" @keydown.esc.stop="pick(undefined)" />
    <div v-if="open" id="review-results" class="matches" role="listbox" aria-label="试点商品">
      <div v-for="(asin, i) of matches" :id="'review-option-' + i" :key="asin" role="option" class="mono"
        :aria-selected="value === asin" :class="{ active: index === i }" @mousedown.prevent @click="pick(asin)">
        {{ asin }}
      </div>
      <div v-if="!matches.length" class="muted">未找到匹配商品</div>
    </div>
  </div>
</template>

<style scoped>
.picker { position:relative; width:188px }
.matches {
  position:absolute; z-index:3; top:calc(100% + 5px); left:0; width:100%; padding:5px;
  max-height:205px; overflow:auto; border:1px solid var(--line); background:var(--surface);
  border-radius:9px; box-shadow:var(--pop); overscroll-behavior:contain;
}
.matches > div { padding:7px 10px; border-radius:6px; font-size:13px }
.matches [role=option] { cursor:pointer }
.matches [role=option]:hover,.matches .active { background:var(--tint); color:var(--accent) }
[aria-selected=true] { font-weight:700 }
</style>
