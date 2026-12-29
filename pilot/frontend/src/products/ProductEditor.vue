<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { api, ApiError, can } from '../api'
import Icon from '../components/Icon.vue'
import ProductIdentity from '../ops/ProductIdentity.vue'
import { useOps } from '../ops/context'
import { read } from '../rbac/model'
import { toast } from '../motion'
import { categories, categoryLabel, format, valueFor, type Product } from './metrics'
import { batchStatus, family, parentPath, type Family, type Batch } from './keywordData'
import { useEditGuard } from './useEditGuard'
import UnsavedPrompt from './UnsavedPrompt.vue'

const props = defineProps<{ item:Product; release:number; bulk?:boolean }>()
const emit = defineEmits<{ close:[]; saved:[]; reload:[] }>()
const ops = useOps()
const modal = ref<HTMLDialogElement>()
const child = props.item.child_asin
const asin = child || props.item.parent_asin
const bulk=!!props.bulk&&!child
const targeting=bulk||!!child
const initial = bulk?'':child ? String(props.item.target_acos??'') : props.item.category
const value = ref(initial)
const issue = ref('')
const stale = ref(false)
const saving = ref(false)
const controller = new AbortController()
const directory=shallowRef<Family>()
const overwrite=ref(false)
const fetching=ref(false)
const results=shallowRef<Batch>()
const title=bulk?'批量设置子体目标 ACOS':child?'修改单款目标 ACOS':'修改父体品类'
const {asking,guard,discard,keep}=useEditGuard(()=>value.value!==initial||overwrite.value,()=>saving.value)
const eligible=computed(()=>directory.value?.children.filter(t=>overwrite.value||t.target_acos==null)??[])
const nextValue=computed(()=>/^\d{1,4}(?:\.\d{1,2})?$/.test(value.value))
type Impact = { revision:number; add:string[]; remove:string[]; add_count:number; remove_count:number }
const {data:impact,loading,problem,reload,denied}=read<Impact>(()=>
  !targeting && can('category:write') && value.value!==initial && Object.hasOwn(categories,value.value)
    ? parentPath(asin)+'/category-impact?category='+encodeURIComponent(value.value)
    : '')
const outdated=computed(()=>!!impact.value&&impact.value.revision!==props.item.category_revision)
const disabled = computed(() => saving.value || stale.value || asking.value || initial === value.value || (
  targeting ? !can('profile:write') || (!!value.value && !nextValue.value) || (bulk&&!eligible.value.length)
    : !can('category:write') || !Object.hasOwn(categories,value.value) || !impact.value || outdated.value))

function close(){guard(()=>modal.value?.close())}
function reloadProduct(){
  guard(()=>{
    modal.value?.close()
    emit('reload')
  })
}
async function roster(){
  if(!bulk||!can('profile:write')||fetching.value)return
  fetching.value=true
  issue.value=''
  try{
    directory.value=await family(asin,props.release,controller.signal)
  }catch(error){
    stale.value=error instanceof ApiError&&error.status===409
    issue.value=error instanceof Error?error.message:'子体清单未加载，请重试。'
  }finally{fetching.value=false}
}
onMounted(() => {modal.value?.showModal();void roster()})
onBeforeUnmount(() => controller.abort())
function saved(message:string){
  toast(message)
  modal.value?.close()
  emit('saved')
}
async function save() {
  if (disabled.value) return
  if (ops.range.release_id!==props.release) {
    stale.value=true
    issue.value='商品数据已更新。请重新载入后再编辑。'
    return
  }
  issue.value=''
  saving.value=true
  try {
    if(bulk){
      const children=eligible.value.map(({child_asin,revision})=>({child_asin,revision}))
      const batch=await api<Batch>(parentPath(asin)+'/target-acos',{
        method:'POST',signal:controller.signal,
        body:JSON.stringify({release_id:props.release,children,target_acos:value.value,overwrite:overwrite.value}),
      })
      if(controller.signal.aborted)return
      results.value=batch
      const success=batch.items.filter(x=>x.status==='saved').length
      if(batch.items.some(x=>x.status!=='saved'&&x.status!=='unchanged')){
        stale.value=true
        issue.value='部分子体已被其他人更新。请刷新清单后再编辑。'
        if(success)emit('saved')
        return
      }
      saved(success?'已更新 '+success+' 款子体的目标':'所选子体的目标无需修改')
      return
    }
    const path = child ? child+'/target-acos' : 'parents/'+asin+'/category'
    const patch = child ? { revision:props.item.profile_revision, target_acos:value.value||null }
      : { revision:props.item.category_revision, category:value.value }
    await api('/api/v2/products/'+path,{
      method:'PUT',body:JSON.stringify({ release_id:props.release,...patch }),signal:controller.signal,
    })
    if (!controller.signal.aborted) saved(child?'单款目标已更新':'父体品类已更新')
  } catch (error) {
    if (controller.signal.aborted) return
    stale.value = error instanceof ApiError && error.status===409
    issue.value = error instanceof Error ? error.message : '未能保存，请先核对当前值。'
  } finally { saving.value=false }
}
</script>
<template>
  <dialog ref="modal" @cancel.prevent="close" @close="emit('close')" aria-labelledby="edit-item">
    <form class="stack" @submit.prevent="save">
      <div class="section-head">
        <h2 id="edit-item">{{title}}</h2>
        <button type="button" class="btn ghost sm" :disabled="saving" aria-label="关闭" @click="close"><Icon name="x"/></button>
      </div>
      <ProductIdentity :asin="asin" :title="item.title" :finish="item.finish" />
      <template v-if="targeting">
        <label class="field">目标 ACOS（%）
          <input :value="value" inputmode="decimal" pattern="[0-9]{1,4}(\.[0-9]{1,2})?" maxlength="7"
                 :placeholder="bulk?'输入统一目标，如 35':'留空取消单款目标'" :disabled="saving" autofocus
                 @input="value=($event.target as HTMLInputElement).value.trim()"/>
        </label>
        <small v-if="value&&!nextValue" class="muted">请输入 0 至 9999.99 之间的数字，最多保留两位小数。</small>
        <template v-if="bulk">
          <fieldset :disabled="saving||stale" class="scope">
            <legend>应用到该父体下的子体</legend>
            <label><input type="radio" name="strategy" v-model="overwrite" :value="false"/>仅填充未设目标的子体</label>
            <label><input type="radio" name="strategy" v-model="overwrite" :value="true"/>覆盖全部子体</label>
          </fieldset>
          <p v-if="fetching" role="status">正在核对完整子体清单…</p>
          <template v-if="directory">
            <div class="notice" :class="{warning:overwrite}" role="status">
              <strong>{{eligible.length}} / {{directory.children.length}} 款将应用新目标。</strong>
              {{item.subtotal?'包含当前筛选外的款式。':''}}
              {{overwrite?'将覆盖已有的单款目标。':eligible.length?'已有目标保持不变。':'目前没有待填充的子体。'}}
            </div>
            <details>
              <summary>核对款式和原目标</summary>
              <div class="list">
                <div v-for="v in directory.children" :key="v.child_asin" class="line">
                  <span>{{v.finish||'—'}} · {{v.child_asin}}</span>
                  <span>{{format('acos',v.target_acos)}} → {{value&&nextValue&&(overwrite||v.target_acos==null)?value+'%':'保持原值'}}</span>
                </div>
              </div>
            </details>
          </template>
          <div v-if="stale&&results" class="list">
            <div v-for="row in results.items" :key="row.child_asin" class="line">
              <span>{{row.child_asin}}</span><b>{{batchStatus[row.status]}}</b>
            </div>
          </div>
        </template>
        <small v-else class="muted">当前实际 ACOS {{ format('acos',valueFor('acos',item.metrics)) }}。保存后，超目标筛选会随之更新。</small>
      </template>
      <template v-else>
        <fieldset :disabled="saving">
          <legend>当前品类 · {{ categoryLabel(item.category) }}</legend>
          <label v-for="(label,code) in categories" :key="code">
            <input type="radio" :value="code" v-model="value"/> {{ label }}
          </label>
        </fieldset>
        <div v-if="loading" class="notice" role="status">正在核对账号可见范围…</div>
        <div v-else-if="problem" class="notice danger" role="alert">
          {{problem}}
          <button v-if="!denied" class="btn sm" type="button" @click="reload">重新核对</button>
        </div>
        <div v-else-if="outdated" class="notice warning" role="alert">其他人已修改品类，请重新载入商品后核对。</div>
        <div v-else-if="impact" data-category-impact class="notice impact"
             :class="{warning:impact.remove_count||impact.add_count}" role="status">
          <strong>品类变更将应用至整个父体</strong>
          <p>新增可见账号 {{impact.add_count}} 个
            <span v-if="can('rbac:manage')&&impact.add?.length"> · {{impact.add.join('、')}}</span>
          </p>
          <p>不再可见账号 {{impact.remove_count}} 个
            <span v-if="can('rbac:manage')&&impact.remove?.length"> · {{impact.remove.join('、')}}</span>
          </p>
        </div>
        <div v-else class="notice warning">修改会应用到整个父体，也会影响按品类授权的账号。</div>
      </template>
      <div v-if="issue" class="notice danger" role="alert">
        {{issue}}
        <button v-if="bulk&&!directory&&!stale" class="btn sm" type="button" @click="roster">重新读取</button>
      </div>
      <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
      <div v-else class="toolbar">
        <button type="button" @click="close" :disabled="saving">取消</button>
        <button v-if="stale||outdated" class="btn primary" type="button" @click="reloadProduct">重新载入商品</button>
        <button v-else class="btn primary" :disabled="disabled">{{ saving?'正在保存…':'确认保存' }}</button>
      </div>
    </form>
  </dialog>
</template>
<style scoped>
fieldset{margin:0;border-radius:8px;border:1px solid var(--line);padding:10px;min-width:0}
fieldset label{display:inline-flex;align-items:center;gap:2px;cursor:pointer;margin-right:8px}
fieldset legend{color:var(--muted);font-size:12px}
.scope label{display:flex;gap:5px;padding:6px}
.toolbar{justify-content:flex-end}
.impact,.list{max-height:26vh;overflow:auto}
.impact p{margin-top:5px}
summary{cursor:pointer;color:var(--accent)}
.line{display:flex;justify-content:space-between;flex-wrap:wrap;gap:5px;margin-block:7px}
@media(max-width:540px){dialog{padding:16px}}
</style>
