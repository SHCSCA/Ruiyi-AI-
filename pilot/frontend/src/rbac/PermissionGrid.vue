<script setup lang="ts">
import { computed } from 'vue'
import type { Permission } from './model'
const props=defineProps<{permissions:Permission[];selected:string[];readonly?:boolean;inactive?:boolean}>()
const emit=defineEmits<{change:[codes:string[]]}>()
const groups=computed(()=>[
  {title:'运营工作台',items:props.permissions.filter(p=>!p.admin_only)},
  {title:'管理后台 · 仅限超级管理员',items:props.permissions.filter(p=>p.admin_only)},
])
function toggle(item:Permission) {
  if(props.readonly||item.admin_only)return
  const list=props.selected
  emit('change',list.includes(item.code)?list.filter(code=>code!==item.code):[...list,item.code])
}
</script>
<template>
  <div class="stack">
    <fieldset v-for="group in groups" :key="group.title">
      <legend>{{group.title}} · {{group.items.length}} 项</legend>
      <div class="matrix">
        <label v-for="item in group.items" :key="item.code" class="rb-label"
               :class="{fixed:readonly||item.admin_only,assigned:selected.includes(item.code)}">
          <input class="rb-check" type="checkbox" :value="item.code" :data-permission="inactive?undefined:item.code"
                 :disabled="readonly||item.admin_only" :checked="selected.includes(item.code)" @change="toggle(item)"/>
          <span class="rb-content">{{item.label}} <span class="rb-code">{{item.code}}</span></span>
        </label>
      </div>
    </fieldset>
  </div>
</template>
<style scoped>
.matrix{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(190px,100%),1fr));gap:8px}
.rb-label{border-radius:8px;border:1px solid var(--line);padding:9px 11px;gap:10px;
  color:var(--secondary);transition:background var(--fast),border-color var(--fast)}
.rb-label.fixed{cursor:default;color:var(--muted);background:var(--subtle)}
.rb-label.assigned{color:var(--accent);background:var(--tint);border-color:var(--aqua)}
.rb-label:not(.fixed):hover{border-color:var(--brand)}
.rb-label.fixed input{cursor:default;opacity:1}
.rb-code{display:block;font-size:11px}
</style>
