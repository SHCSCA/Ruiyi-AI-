<script setup lang="ts">
import { computed, onBeforeUnmount, shallowRef, watch } from 'vue'
import { reduced } from '../motion'
import { can } from '../api'
import { useOps } from '../ops/context'
import { usePageAlerts } from '../alerts/markers'
import AlertChip from '../alerts/AlertChip.vue'
import ProductIdentity from '../ops/ProductIdentity.vue'
import { categoryLabel, format, labels, missing, numberOf, valueFor, type Field, type Product } from './metrics'
import type { Column } from './matrixColumns'

const props = defineProps<{
  items:Product[]; columns:Column[]; compact:boolean; flat:boolean; inactive:boolean
  sortBy:string; order:'asc'|'desc'
  expanded:ReadonlySet<string>; closing:ReadonlySet<string>
}>()
const emit = defineEmits<{
  edit:[row:Product]; words:[row:Product]; sort:[field:Field]; toggle:[asin:string]; targets:[row:Product]
}>()
const ops = useOps()
function toggle(asin:string) {
  if(!props.inactive)emit('toggle',asin)
}
function above(item:Product) {
  const target = numberOf(item.target_acos), actual = numberOf(valueFor('acos',item.metrics))
  return target!==null && actual!==null && actual>target
}
function targets(item:Product) {
  const rows=item.children??[]
  const specified=rows.filter(r=>numberOf(r.target_acos)!==null)
  const comparable=specified.filter(r=>numberOf(valueFor('acos',r.metrics))!==null)
  const exceeded=comparable.filter(above).length
  if(!specified.length)return '未设目标'
  if(exceeded)return exceeded+'/'+comparable.length+' 超目标'
  if(specified.length===rows.length&&specified.every(r=>numberOf(r.target_acos)===numberOf(rows[0].target_acos))){
    return '统一目标 '+numberOf(rows[0].target_acos)+'%'
  }
  if(comparable.length===rows.length)return '全部达标'
  return specified.length+'/'+rows.length+' 已设'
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
// Cache the immutable report cells independently of expansion. Reuse the same image props
// when a sibling opens so ProductIdentity does not restart its thumbnail watchers.
function prepare(row:Product) {
  const cells=props.columns.map(col=>({
    id:col.id, target:col.fields.includes('acos'),
    lines:col.fields.map((field,j)=>({
      field, hint:missing(row.metrics,field), text:format(field,valueFor(field,row.metrics)),
      prefix:j?prefixes[field]:'', lead:!j,
    })),
  }))
  return {row,cells,cover:images(row),over:above(row),
    goal:row.child_asin?format('acos',row.target_acos):targets(row)}
}
const prepared=computed(()=>{
  // Limit pre-layout to small pages. Large pages still mount only open families.
  const warm=props.items.reduce((n,r)=>n+(r.children?.length??0),0)<=48
  return props.items.map(row=>({
    item:prepare(row),warm,
    children:computed(()=>(row.children??[]).map(prepare)),
  }))
})
// Revealing the whole page in one style change still made the first frame
// expensive. Fill the visible area first, then continue down the same page.
const pending=shallowRef<ReadonlySet<string>>(new Set())
let frame=0
function cancelReveal(){
  cancelAnimationFrame(frame)
  if(pending.value.size)pending.value=new Set()
}
watch(()=>[...props.expanded],(keys,prior)=>{
  cancelAnimationFrame(frame)
  const before=new Set(prior)
  const queue:string[]=[]
  for(const p of props.items){
    if(!keys.includes(p.parent_asin))continue
    for(const child of p.children??[]){
      const asin=child.child_asin
      if(asin&&(!before.has(p.parent_asin)||pending.value.has(asin)))queue.push(asin)
    }
  }
  if(reduced.matches||queue.length<=5){cancelReveal();return}
  const size=Math.max(5,Math.ceil(queue.length/6))
  function advance(){
    queue.splice(0,size)
    pending.value=new Set(queue)
    if(queue.length)frame=requestAnimationFrame(advance)
  }
  advance()
})
watch(()=>props.items,cancelReveal)
reduced.addEventListener('change',cancelReveal)
onBeforeUnmount(()=>{
  cancelAnimationFrame(frame)
  reduced.removeEventListener('change',cancelReveal)
})
const rows=computed(()=>{
  let i=0
  return prepared.value.flatMap(({item,warm,children})=>{
    const key=item.row.parent_asin
    const visible=props.expanded.has(key)
    const leaving=props.closing.has(key)
    const members=!props.flat&&(warm||visible)?children.value:[]
    return [{item,index:-1,hidden:false,leaving},
      ...members.map(child=>{
        const hidden=!visible||pending.value.has(child.row.child_asin??'')
        return {item:child,index:hidden?-2:Math.min(8,i++),hidden,leaving}
      })]
  })
})
const markerKey=(row:Product)=>({parent_asin:row.parent_asin,child_asin:row.child_asin||undefined})
const {marker}=usePageAlerts('matrix',()=>{
  const active=[]
  for(const parent of props.items){
    active.push(markerKey(parent))
    if(!props.flat&&props.expanded.has(parent.parent_asin)){
      for(const child of parent.children??[])active.push(markerKey(child))
    }
  }
  return active
},()=>!props.inactive)
</script>
<template>
  <div tabindex="0" class="table-wrap grid" :class="{dense:compact}" aria-label="父子体商品指标">
    <table :style="compact?{}:{minWidth:(410+columns.length*113)+'px'}">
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
        <tr v-for="{item:{row,cells,cover,over,goal},index,hidden,leaving} in rows" :key="row.child_asin||row.parent_asin"
            v-memo="[row,index,cells,!row.child_asin&&expanded.has(row.parent_asin),leaving,compact,flat,inactive,ops.selection.child_asin,marker(markerKey(row))]"
            :inert="hidden||(!!row.child_asin&&leaving)" :aria-hidden="hidden||(!!row.child_asin&&leaving)?'true':undefined"
            :class="{parent:!row.child_asin,folded:hidden,hit:row.child_asin && row.child_asin===ops.selection.child_asin,
              'motion-row':index>=0&&index<8,leaving:index>=0&&index<8&&leaving}"
            :style="index>=0&&index<8?{'--i':index}:undefined"
            :data-asin="row.child_asin||row.parent_asin"
            @click="!row.child_asin && toggle(row.parent_asin)">
          <td class="name-cell">
            <div class="identity-cell">
              <button v-if="!row.child_asin" class="expand"
                      :aria-expanded="expanded.has(row.parent_asin)&&!closing.has(row.parent_asin)"
                      :aria-label="(expanded.has(row.parent_asin)&&!closing.has(row.parent_asin)?'收起':'展开')+row.parent_asin"
                      :disabled="inactive" @click.stop="toggle(row.parent_asin)">
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                  <path d="m6 3 5 5-5 5" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" />
                </svg>
              </button>
              <span v-else-if="!flat" class="branch"></span>
              <div class="product">
                <ProductIdentity :asin="row.child_asin||row.parent_asin" :image-asins="cover" :title="row.title"
                     :finish="row.finish" :size="compact && row.child_asin ? 32 : 44" />
                <AlertChip :item="marker(markerKey(row))" :locked="inactive"/>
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
          <td v-for="cell in cells" :key="cell.id" class="num" :class="{'cost-column':cell.id==='spend'}">
            <div v-for="line in cell.lines" :key="line.field" class="value"
                 :title="line.hint" :class="{lead:line.lead,accent:line.field==='spend',
                   teal:line.field==='tacos',warn:line.field==='acos'&&over}">
              {{line.prefix}}{{line.text}}
            </div>
            <template v-if="cell.target && row.child_asin">
              <button v-if="can('profile:write')" class="edit" :class="{over}"
                      :disabled="inactive" @click="emit('edit',row)" :aria-label="'编辑目标 ACOS '+row.child_asin">
                {{ over?'超目标':'目标' }} {{ goal }} ✎
              </button>
              <span v-else class="value" :class="{warn:over}">
                {{ over?'超目标':'目标' }} {{ goal }}
              </span>
            </template>
            <template v-else-if="cell.target">
              <button v-if="can('profile:write')" :disabled="inactive" class="edit" data-bulk-acos
                      :aria-label="'批量设置目标 ACOS '+row.parent_asin"
                      :title="row.subtotal?'摘要仅含筛选出的款式。点此核对完整父体范围。':'点此为旗下子体批量设目标'"
                      @click.stop="emit('targets',row)">{{goal}} ✎</button>
              <span v-else class="value">{{goal}}</span>
            </template>
          </td>
          <td class="actions" @click.stop>
            <div class="actions-inner">
              <button v-if="can('matrix:read')" class="words" :disabled="inactive" data-core-words
                      @click="emit('words',row)">核心词
                <span v-if="!row.child_asin && row.keyword_count" class="count">{{row.keyword_count}}</span>
              </button>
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
.grid{max-height:min(70vh,960px);contain:layout paint;overflow-anchor:none;scrollbar-gutter:stable}
table{table-layout:fixed;width:100%;min-width:900px}
/* Native collapsed rows keep cell geometry but reserve no height. The scrollbar
   gutter keeps column widths identical when the first child makes the grid scroll. */
tr.folded{visibility:collapse;pointer-events:none}
.grid :is(td,th){padding:10px 12px}
.grid.dense :is(td,th){padding:9px 4px;white-space:normal;overflow-wrap:anywhere}
.grid.dense :is(td,th):first-child{padding-left:8px}
.name-cell,.actions{position:sticky;z-index:2}
.name-cell{left:0;width:247px;box-shadow:1px 0 var(--line)}
.actions{right:0;width:184px;box-shadow:-1px 0 var(--line);text-align:center}
th.name-cell,th.actions{z-index:3}
.dense .name-cell{min-width:0;width:20%}
.grid .actions{white-space:nowrap;overflow-wrap:normal;padding-inline:5px}
.dense .actions{width:172px}
.grid.dense .cost-column{width:clamp(94px,7.1vw,120px);min-width:94px;padding-inline:6px 9px;text-align:right}
.grid.dense .cost-column .sort{display:inline-flex;align-items:center;white-space:nowrap;justify-content:flex-end;padding-inline:0}
.identity-cell{display:flex;align-items:center;gap:4px}
.product{min-width:0;flex:1}
.branch{width:13px;height:14px;margin:0 4px;border-left:1px solid var(--control);border-bottom:1px solid var(--control);border-radius:0 0 0 4px;flex-shrink:0}
.expand{padding:2px;background:transparent;color:var(--accent);border:none;min-height:28px}
.expand svg{transition:transform var(--t-fast) var(--ease-out)}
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
.actions-inner{display:flex;align-items:center;justify-content:center;gap:4px;flex-wrap:nowrap}
.actions-inner button{white-space:nowrap;min-height:28px;border-radius:6px;padding:4px 6px;font-size:11px;gap:3px;flex:none}
.count{color:var(--accent);font-size:10px;line-height:16px;padding:0 3px;border-radius:5px;
  background:color-mix(in srgb,var(--brand) 12%,transparent);font-weight:700}
.words{color:var(--accent);background:var(--tint);border-color:var(--aqua)}
@media(prefers-reduced-motion:no-preference){
  tr.leaving{animation:matrix-out var(--t-panel-out) var(--ease-in) both}
}
@keyframes matrix-out{to{opacity:0;translate:0 -4px}}
@media(min-width:1500px){.dense .actions{width:184px}.dense .lead{font-size:13px}.actions-inner button{font-size:12px}}
@media(min-width:851px) and (max-width:1330px){
  .grid.dense .name-cell{width:18.5%}
  .grid.dense .cost-column{min-width:86px;width:86px}
  .grid.dense .sort{font-size:11px;padding-inline:0}
}
@media(max-width:850px){.actions{right:auto;box-shadow:none}.dense .name-cell,.name-cell{width:163px}.grid{max-height:70dvh}}
@media(max-width:440px){
  .grid .actions{width:152px;padding-inline:3px}
  .actions-inner button{padding-inline:4px}
  .dense .name-cell,.name-cell{width:151px}
  .grid .identity-cell :deep(.thumb){width:30px!important;height:30px!important}
}
@media(max-width:379px){.name-cell{left:auto;box-shadow:none}}
</style>
