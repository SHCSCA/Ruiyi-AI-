<script setup lang="ts">
import { computed, ref } from 'vue'
import { can } from '../api'
import { useOps } from '../ops/context'
import ProductIdentity from '../ops/ProductIdentity.vue'
import { categoryLabel, format, labels, missing, numberOf, type Field, type Product } from './metrics'
import type { Column } from './matrixColumns'

const props = defineProps<{
  items:Product[]; columns:Column[]; compact:boolean; flat:boolean; inactive:boolean
  sortBy:string; order:'asc'|'desc'
}>()
const emit = defineEmits<{ edit:[row:Product]; words:[row:Product]; sort:[field:Field] }>()
const ops = useOps()
const expanded = ref(new Set<string>(ops.selection.parent_asin?[ops.selection.parent_asin]:[]))
const rows = computed(() => props.items.flatMap(item => expanded.value.has(item.parent_asin) && !props.flat
  ? [item,...(item.children??[])] : [item]))
function toggle(asin:string) {
  if (props.inactive) return
  if (!expanded.value.delete(asin)) expanded.value.add(asin)
}
function above(item:Product) {
  const target = numberOf(item.target_acos), actual = numberOf(item.metrics.acos)
  return target!==null && actual!==null && actual>target
}
function title(col:Column) {
  return col.fields.map(k=>labels[k]).join(' / ')
}
type Illustrated = Product & { has_image?: boolean }
function images(row: Illustrated) {
  if (row.child_asin) return [row.child_asin]
  const children = (row.children ?? []).filter((c: Illustrated)=>c.has_image && c.child_asin)
  const candidates = children.map(c=>c.child_asin!)
  if (row.has_image || !candidates.length) candidates.unshift(row.parent_asin)
  return candidates
}
function browse(row:Product,view:'ads'|'terms') {
  ops.navigate(view,{parent_asin:row.parent_asin,child_asin:row.child_asin??undefined})
}
const prefixes: Partial<Record<Field,string>> = {
  cvr:'订单 ',volume_cvr:'销量 ',page_views:'浏览 ',orders:'订单 ',units:'销量 ',ad_orders:'广告单 ',
  ad_units:'广告件 ',natural_share:'自然 ',natural_orders:'自然单 ',cpc:'CPC ',ad_cvr:'转化 ',
  ctr:'CTR ',clicks:'点击 ',dos:'天数 ',roas:'回报 ',
}
</script>
<template>
  <div tabindex="0" class="table-wrap grid" :class="{dense:compact}" aria-label="父子体商品指标">
    <table>
      <thead>
        <tr>
          <th class="name-cell">商品 / 款式 / ASIN</th>
          <th v-for="col in columns" :key="col.id" class="num" :class="{'cost-column':col.id==='spend'}" :title="title(col)"
              :aria-sort="sortBy===col.fields[0] ? order==='asc'?'ascending':'descending' : undefined">
            <button :disabled="inactive" class="sort"
                    :title="'按'+labels[col.fields[0]]+'排序'" @click="emit('sort',col.fields[0])">
              {{ col.title }}<span v-if="sortBy===col.fields[0]">{{ order==='asc'?'↑':'↓' }}</span>
            </button>
          </th>
          <th class="actions">操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.child_asin||row.parent_asin"
            :class="{parent:!row.child_asin,hit:row.child_asin && row.child_asin===ops.selection.child_asin}"
            :data-asin="row.child_asin||row.parent_asin"
            @click="!row.child_asin && toggle(row.parent_asin)">
          <td class="name-cell">
            <div class="identity-cell">
              <button v-if="!row.child_asin" class="expand" :aria-expanded="expanded.has(row.parent_asin)"
                      :aria-label="(expanded.has(row.parent_asin)?'收起':'展开')+row.parent_asin"
                      :disabled="inactive" @click.stop="toggle(row.parent_asin)">
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                  <path d="m6 3 5 5-5 5" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" />
                </svg>
              </button>
              <span v-else-if="!flat" class="branch"></span>
              <div class="product">
                <ProductIdentity :asin="row.child_asin||row.parent_asin" :image-asins="images(row)" :title="row.title"
                     :finish="row.finish" :size="compact && row.child_asin ? 32 : 44" />
                <div v-if="!row.child_asin || flat" class="meta">
                  <button v-if="can('category:write')" class="edit" :disabled="inactive"
                          :aria-label="'调整父体品类 '+row.parent_asin" @click.stop="emit('edit',{...row,child_asin:null,title:null,finish:null})">
                    {{ categoryLabel(row.category) }} ✎
                  </button>
                  <span v-else>{{ categoryLabel(row.category) }}</span>
                  <span v-if="!row.child_asin">{{ row.subtotal?'所选子体小计':(row.children?.length??0)+' 款汇总' }}</span>
                  <span v-else>父 {{ row.parent_asin }}</span>
                </div>
              </div>
            </div>
          </td>
          <td v-for="col in columns" :key="col.id" class="num" :class="{'cost-column':col.id==='spend'}">
            <div v-for="(field,j) in col.fields" :key="field" class="value"
                 :title="missing(row.metrics,field)" :class="{
                   lead:!j, accent:field==='spend', teal:field==='tacos',
                   warn:field==='acos' && above(row)}">
              <span v-if="j>0">{{ prefixes[field] }}</span>{{ format(field,row.metrics[field]) }}
            </div>
            <template v-if="col.fields.includes('acos') && row.child_asin">
              <button v-if="can('profile:write')" class="edit" :class="{over:above(row)}"
                      :disabled="inactive" @click="emit('edit',row)" :aria-label="'编辑目标 ACOS '+row.child_asin">
                {{ above(row)?'超目标':'目标' }} {{ format('acos',row.target_acos) }} ✎
              </button>
              <span v-else class="value" :class="{warn:above(row)}">
                {{ above(row)?'超目标':'目标' }} {{ format('acos',row.target_acos) }}
              </span>
            </template>
          </td>
          <td class="actions" @click.stop>
            <div class="actions-inner">
              <button v-if="row.child_asin && can('matrix:read')" class="words" :disabled="inactive"
                      @click="emit('words',row)">核心词</button>
              <button v-if="can('ads:read')" :disabled="inactive" @click="browse(row,'ads')">广告</button>
              <button v-if="can('terms:read')" :disabled="inactive" @click="browse(row,'terms')">搜索词</button>
            </div>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
<style scoped>
.grid{max-height:min(70vh,960px)}
table{min-width:max-content}
.dense table{table-layout:fixed;width:100%;min-width:1020px}
.grid :is(td,th){padding:10px 12px}
.grid.dense :is(td,th){padding:9px 4px;white-space:normal;overflow-wrap:anywhere}
.grid.dense :is(td,th):first-child{padding-left:8px}
.name-cell,.actions{position:sticky;z-index:2}
.name-cell{left:0;min-width:247px;max-width:312px;box-shadow:1px 0 var(--line)}
.actions{right:0;box-shadow:-1px 0 var(--line);text-align:center}
th.name-cell,th.actions{z-index:3}
.dense .name-cell{min-width:0;width:21%}
.dense .actions{width:100px}
.grid.dense .cost-column{width:clamp(94px,7.1vw,120px);min-width:94px;padding-inline:6px 9px;text-align:right}
.grid.dense .cost-column .sort{display:inline-flex;align-items:center;white-space:nowrap;justify-content:flex-end;padding-inline:0}
.identity-cell{display:flex;align-items:center;gap:4px}
.product{min-width:0;flex:1}
.branch{width:13px;height:14px;margin:0 4px;border-left:1px solid var(--control);border-bottom:1px solid var(--control);border-radius:0 0 0 4px;flex-shrink:0}
.expand{padding:2px;background:transparent;color:var(--accent);border:none;min-height:28px}
.expand svg{transition:transform 150ms var(--ease)}
.expand[aria-expanded=true] svg{transform:rotate(90deg)}
.meta{display:flex;align-items:center;gap:7px;margin-top:4px;font-size:11px;color:var(--muted);flex-wrap:wrap}
tr.parent{cursor:pointer}
tr.parent td{background:color-mix(in srgb,var(--info) 4%,var(--surface))}
tr.hit td{background:var(--tint)}
tbody tr:hover td{background:color-mix(in srgb,var(--brand) 6%,var(--surface))}
.sort,.edit{min-height:0;border:0;background:none;padding:2px;font-weight:550;font-size:12px;gap:2px;color:inherit;justify-content:flex-end}
.sort{line-height:1.4;text-align:right;white-space:normal}
.sort span{color:var(--accent)}
.value{display:block;font-size:11px;color:var(--muted);line-height:1.55}
.lead{font-size:13px;font-weight:600;color:var(--text)}
.dense .lead{font-size:12px}
.teal,.edit,.edit:enabled:hover{color:var(--accent)}
.edit{border-radius:5px;background:var(--tint);font-size:11px;padding:1px 4px;line-height:1.45}
.accent{color:var(--info)}
.warn,.over,.over:enabled:hover{color:var(--danger)}
.over{background:var(--danger-tint)}
.actions-inner{display:flex;align-items:center;justify-content:center;gap:3px;flex-wrap:wrap}
.actions-inner button{min-height:24px;border-radius:6px;padding:3px 5px;font-size:11px}
.words{color:var(--accent);background:var(--tint);border-color:var(--aqua)}
@media(min-width:1500px){.dense .actions{width:130px}.dense .lead{font-size:13px}}
</style>
