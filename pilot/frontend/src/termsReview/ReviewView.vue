<script setup lang="ts">
import {computed,nextTick,onScopeDispose,ref,shallowRef,watch} from 'vue'
import {can,session} from '../api'
import {vSlide} from '../motion'
import {useOps,type Entity} from '../ops/context'
import EntityPicker from '../ops/EntityPicker.vue'
import ThumbImage from '../ops/ThumbImage.vue'
import StateFeedback from '../components/StateFeedback.vue'
import {useRead} from '../ads/query'
import {usd} from '../ads/model'
import {closedLabel,endpoint,focusKey,reviewRange,tones,type Group,type Page,type Queue,type Scope} from './review'
import ReviewDrawer from './ReviewDrawer.vue'
const ops=useOps()
const matrix=computed(()=>can('matrix:read'))
const queue=ref<Queue>(ops.selection.reviewQueue||'todo')
const queues=[{key:'todo',text:'待处理'},{key:'blocked',text:'系统已拦住'}] as const
const parent=ref(matrix.value?ops.selection.parent_asin:undefined)
const search=ref(ops.selection.reviewSearch||'')
const cursors=ref<string[]>([])
const failed=ref(new Set<string>())
const opened=shallowRef<Group>()
const listRoot=ref<HTMLElement>()
const focus=ref('')
const resolving=ref(false)
const notice=ref('')
let generation=0
function clearFocus(){
  ++generation
  resolving.value=false
  focus.value=''
  notice.value=''
  delete ops.selection.campaign_id
  delete ops.selection.group_id
  delete ops.selection.reviewTerm
}
async function locate(){
  const {campaign_id,group_id}=ops.selection
  if(!campaign_id||!group_id)return
  const key=++generation
  resolving.value=true
  try{
    const match=await focusKey(campaign_id,group_id)
    if(key===generation)focus.value=match
  }catch{
    if(key===generation)notice.value='无法定位原广告组，已显示全部可见记录。'
  }finally{
    if(key===generation)resolving.value=false
  }
}
void locate()
onScopeDispose(()=>{generation++})
const period=computed(()=>reviewRange(ops.context.closed_through))
const scope=computed<Scope>(()=>({
  release:ops.range.release_id,queue:queue.value,parent:parent.value,search:search.value,
  focus:focus.value,cursor:cursors.value.at(-1),
}))
const source=computed(()=>resolving.value||!can('terms:read')?'':endpoint(scope.value))
const {data,issue,busy,denied,current,load}=useRead<Page>(source,200)
const showQueue=computed(()=>focus.value&&data.value?.queue||queue.value)
const filtered=computed(()=>!!(focus.value||parent.value||search.value.trim()))
const message=computed(()=>filtered.value?'当前筛选条件下没有匹配的广告组。':
  showQueue.value==='todo'?'暂时没有需要核查的无单搜索词。':'当前没有被拦住的广告组。')
const title=(row:Group)=>matrix.value&&row.product?row.product:row.campaign||'广告活动'
const caption=(row:Group)=>[matrix.value&&row.product?row.campaign:'',row.group].filter(Boolean).join(' · ')
const picture=(row:Group)=>[row.asin,row.parent_asin].find(key=>key&&!failed.value.has(key))||''
watch([queue,parent,search,()=>ops.range.release_id],()=>{
  cursors.value=[]
  opened.value=undefined
},{flush:'sync'})
watch(search,()=>{
  ops.selection.reviewSearch=search.value
  clearFocus()
})
watch(session,()=>{
  clearFocus()
  opened.value=undefined
  parent.value=undefined
  search.value=''
  cursors.value=[]
  data.value=undefined
  if(can('terms:read'))void load()
})
function pick(item:Entity|null){
  clearFocus()
  parent.value=item?.parent_asin||item?.asin||item?.id
  ops.selection.parent_asin=parent.value
}
function change(next:Queue){
  if(!focus.value&&next===queue.value)return
  clearFocus()
  queue.value=next
  ops.selection.reviewQueue=next
}
function reset(){
  pick(null)
  search.value=''
}
function browse(){
  if(ops.selection.reviewFromBrowse)history.back()
  else ops.navigate('terms',{parent_asin:parent.value,fromReview:true})
}
function open(row:Group){
  if(current.value&&can('terms:read'))opened.value=row
}
async function page(next:boolean){
  if(!current.value)return
  const cursor=data.value?.next_cursor
  if(next&&cursor)cursors.value.push(cursor)
  else if(!next&&cursors.value.length)cursors.value.pop()
  await nextTick()
  listRoot.value?.scrollIntoView({block:'start'})
  listRoot.value?.focus({preventScroll:true})
}
</script>
<template>
  <section class="stack review-view">
    <header class="panel-head">
      <div>
        <h1>搜索词与投放</h1>
        <p>从近 30 天无单搜索词中筛出需要核对的广告组。仅供排查，不会自动修改亚马逊投放。</p>
      </div>
      <div v-slide class="slide-track slide-pill" role="group" aria-label="搜索词查看方式">
        <button id="mode-review" type="button" aria-pressed="true">待审查词单
          <span class="count" v-if="data">{{data.counts.todo}}</span>
        </button>
        <button id="mode-browse" type="button" aria-pressed="false" @click="browse">按广告组浏览</button>
      </div>
    </header>
    <section class="panel review-sheet" ref="listRoot" tabindex="-1" aria-label="近 30 天审查">
      <div class="panel-head controls">
        <div class="slide-track slide-pill" role="group" aria-label="审查队列" v-slide>
          <button v-for="option in queues" type="button" :key="option.key"
             :data-review-queue="option.key" :aria-pressed="showQueue===option.key" @click="change(option.key)">
            {{option.text}} <span class="count">{{data?.counts[option.key]??'—'}}</span>
          </button>
        </div>
        <div class="toolbar filters">
          <EntityPicker v-if="matrix" data-review-parent label="产品" kind="product" :value="parent"
             :params="{...period,category:undefined}" @pick="pick"/>
          <input type="search" v-model="search" maxlength="100" aria-label="搜索产品、广告组或搜索词"
            data-review-search placeholder="搜产品、广告组或搜索词…" autocomplete="off">
        </div>
      </div>
      <div class="quiet">
        <span><b>{{closedLabel(period)}}</b> · 近 30 个已结日</span>
        <span v-if="focus||notice" data-review-focus>{{notice||'仅看这条提醒对应的广告组'}}
          <button class="btn sm ghost" @click="clearFocus">查看全部</button>
        </span>
        <span v-else-if="showQueue==='todo'">按广告组汇总，仅核对您有权查看的产品</span>
        <span v-else>这些词暂时不用处理，点开广告组查看原因</span>
      </div>
      <div :aria-busy="busy||resolving" :class="{'is-refreshing':busy&&!!data}">
        <StateFeedback v-if="!data&&(busy||resolving)" state="loading"/>
        <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
        <StateFeedback v-else-if="!data?.items.length" state="empty" :message="message">
          <button v-if="filtered" class="btn sm" @click="reset">清除筛选</button>
        </StateFeedback>
        <template v-else>
          <table class="review-list grid" aria-label="搜索词审查清单">
            <thead><tr>
              <th>产品与广告组</th><th>需要看什么</th><th class="num">近 30 天花费</th><th class="num">操作</th>
            </tr></thead>
            <tbody :key="data.queue">
              <tr v-for="row in data.items" :key="row.group_key" :class="{selected:opened?.group_key===row.group_key}"
                @click="open(row)">
                <td class="identity">
                  <div class="object">
                    <div v-if="matrix" class="thumb">
                      <ThumbImage v-if="picture(row)" :key="picture(row)"
                        :asin="picture(row)" :size="44" width="40" height="40" @unavailable="failed.add(picture(row))"/>
                      <span v-else>暂无图</span>
                    </div>
                    <div class="names">
                      <b :title="title(row)">{{title(row)}}</b>
                      <span class="muted" :title="caption(row)">{{caption(row)}}</span>
                    </div>
                  </div>
                </td>
                <td class="reason">
                  <span class="badge" :class="tones[row.status]">{{row.label}}</span>
                  <span>{{row.reason}}</span>
                </td>
                <td class="num amount">
                  <strong>{{usd(row.spend)}}</strong>
                  <span class="muted">{{row.term_count}} 个词 · {{row.clicks}} 次点击</span>
                </td>
                <td class="num action">
                  <button type="button" class="btn ghost" data-review-open :disabled="!current"
                    :title="'核查 '+row.group" @click.stop="open(row)">核查 ›</button>
                </td>
              </tr>
            </tbody>
          </table>
          <nav v-if="data.next_cursor||cursors.length" class="toolbar pages" aria-label="审查结果分页">
            <span class="muted">共 {{data.total}} 个广告组</span>
            <button class="btn sm" :disabled="!current||!cursors.length" @click="page(false)">上一页</button>
            <span>第 {{cursors.length+1}} 页</span>
            <button class="btn sm" :disabled="!current||!data.next_cursor" @click="page(true)">下一页</button>
          </nav>
        </template>
      </div>
    </section>
    <ReviewDrawer v-if="opened&&can('terms:read')" :key="opened.group_key" :group="opened"
      :scope="{...scope,queue:showQueue}" :focus-term="focus?ops.selection.reviewTerm:undefined"
      @closed="opened=undefined"/>
  </section>
</template>
<style scoped>
.review-view{gap:18px;max-width:1240px}
.panel-head{margin:0;align-items:center}
.review-sheet{padding:0;overflow:hidden;border-radius:14px;scroll-margin-top:84px;outline:none}
.slide-track.slide-pill{border:1px solid var(--line);background:var(--subtle)}
.count{font-size:11px;padding:1px 6px;background:var(--tint);color:var(--accent);border-radius:999px;font-weight:650}
.controls,.quiet{padding:13px 19px;border-bottom:1px solid var(--line)}
.filters{gap:10px}
.filters input{width:212px;background:var(--subtle);border-color:var(--line)}
.filters :deep(button.trigger){max-width:174px}
.quiet{display:flex;align-items:center;justify-content:space-between;gap:6px 14px;flex-wrap:wrap;
  padding-block:10px;background:var(--subtle);font-size:12px;color:var(--muted)}
.quiet b{font-weight:600;color:var(--secondary)}
.quiet button{padding:1px 7px;min-height:22px}
.review-sheet :deep(.feedback){border:0;box-shadow:none}
.review-list{table-layout:fixed}
.review-list th{background:var(--surface);padding:10px 19px}
.review-list th:first-child{width:33%}
.review-list th:nth-child(3){width:172px}
.review-list th:last-child{width:96px}
td{padding:16px 19px;white-space:normal;overflow-wrap:anywhere;vertical-align:middle}
tbody tr{cursor:pointer}
tbody{animation:fade-back var(--t-fast) var(--ease-out)}
tbody tr:is(.selected,:focus-within) td{background:var(--tint)}
.object{display:flex;align-items:center;gap:11px;min-width:0}
.thumb{border-radius:9px;border:1px solid var(--line);background:var(--subtle);width:42px;height:42px;
  display:grid;place-items:center;font-size:11px;flex:none;overflow:hidden;color:var(--muted)}
.thumb img{object-fit:contain}
.names{min-width:0}
.names>*{display:block;text-overflow:ellipsis;white-space:nowrap;overflow:hidden}
.names b{font-size:13.5px;font-weight:600;color:var(--text)}
.names span,.amount span{margin-top:2px}
.reason{font-size:13px;line-height:1.8;color:var(--text);font-weight:550}
.reason .badge{margin-right:8px;white-space:nowrap;vertical-align:1px}
.reason .brand{background:var(--tint);color:var(--accent)}
.amount strong{display:block;color:var(--text);font-size:16px;font-weight:700}
.amount span{display:block}
.action button{white-space:nowrap;padding-inline:4px}
.pages{padding:11px 18px;justify-content:flex-end;border-top:1px solid var(--line);font-size:12px}
.pages .muted{margin-right:auto}
@media(max-width:1070px){
 .review-list th,td{padding-inline:11px}
 .review-list th:nth-child(3){width:140px}
 .review-list th:last-child{width:70px}
 .controls,.quiet{padding-inline:12px}
 .filters input{width:177px}
}
@media(max-width:740px){
 .filters{display:flex;width:100%;flex-wrap:nowrap}
 .filters input{flex:1;width:100px}
 .filters :deep(button.trigger){max-width:128px}
 .controls .slide-track{margin-inline:auto}
 .review-list,.review-list tbody{display:block}
 .review-list thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
 .review-list tr{display:grid;grid-template-columns:minmax(0,1fr) auto;grid-template-areas:"identity identity" "reason reason" "amount action";
  padding:14px;background:var(--surface);gap:10px;border-bottom:1px solid var(--line)}
 .review-list tr:last-child{border-bottom:none}
 .review-list td{background:transparent;border:0;padding:0;min-width:0}
 .review-list tr:is(.selected,:focus-within){background:var(--tint)}
 .identity{grid-area:identity}
 .reason{grid-area:reason}
 .action{grid-area:action;align-self:end}
 .amount{grid-area:amount;display:flex;align-items:baseline;flex-wrap:wrap;gap:0 8px;text-align:left;align-self:center}
 .amount:before{content:'近 30 天花费';font-size:12px;color:var(--muted)}
 .pages{padding:9px 11px;gap:6px}
 .pages .btn{padding-inline:6px}
 .quiet{gap:1px}
}
</style>
