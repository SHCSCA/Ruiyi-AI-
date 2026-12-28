<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, ApiError, can } from '../api'
import ProductIdentity from '../ops/ProductIdentity.vue'
import { useOps } from '../ops/context'
import { read } from '../rbac/model'
import { categories, categoryLabel, format, type Product } from './metrics'

const props = defineProps<{ item:Product; release:number }>()
const emit = defineEmits<{ close:[]; saved:[]; reload:[] }>()
const ops = useOps()
const modal = ref<HTMLDialogElement>()
const child = props.item.child_asin
const asin = child || props.item.parent_asin
const initial = child ? String(props.item.target_acos??'') : props.item.category
const value = ref(initial)
const issue = ref('')
const stale = ref(false)
const saving = ref(false)
const controller = new AbortController()
type Impact = { revision:number; add:string[]; remove:string[]; add_count:number; remove_count:number }
const {data:impact,loading,problem,reload,denied}=read<Impact>(()=>
  !child && can('category:write') && value.value!==initial && Object.hasOwn(categories,value.value)
    ? '/api/v2/products/parents/'+encodeURIComponent(asin)+'/category-impact?category='+encodeURIComponent(value.value)
    : '')
const outdated=computed(()=>!!impact.value&&impact.value.revision!==props.item.category_revision)
const disabled = computed(() => saving.value || stale.value || initial === value.value || (
  child ? !can('profile:write') || (!!value.value && !/^\d{1,4}(?:\.\d{1,2})?$/.test(value.value))
    : !can('category:write') || !Object.hasOwn(categories,value.value) || !impact.value || outdated.value))
onMounted(() => modal.value?.showModal())
onBeforeUnmount(() => controller.abort())
async function save() {
  if (disabled.value) return
  if (ops.range.release_id!==props.release) {
    stale.value=true
    issue.value='商品数据已更新。请重新载入后再编辑。'
    return
  }
  const path = child ? child+'/target-acos' : 'parents/'+asin+'/category'
  const patch = child ? { revision:props.item.profile_revision, target_acos:value.value||null }
    : { revision:props.item.category_revision, category:value.value }
  issue.value=''
  saving.value=true
  try {
    await api('/api/v2/products/'+path,{
      method:'PUT',body:JSON.stringify({ release_id:props.release,...patch }),signal:controller.signal,
    })
    if (!controller.signal.aborted) emit('saved')
  } catch (error) {
    if (controller.signal.aborted) return
    stale.value = error instanceof ApiError && error.status===409
    issue.value = error instanceof Error ? error.message : '未能保存，请先核对当前值。'
  } finally { saving.value=false }
}
</script>
<template>
  <dialog ref="modal" @cancel="saving && $event.preventDefault()" @close="emit('close')" aria-labelledby="edit-item">
    <form class="stack" @submit.prevent="save">
      <div class="section-head">
        <h2 id="edit-item">{{ child?'修改单款目标 ACOS':'修改父体品类' }}</h2>
        <button type="button" class="btn ghost sm" :disabled="saving" aria-label="关闭" @click="modal?.close()">✕</button>
      </div>
      <ProductIdentity :asin="asin" :title="item.title" :finish="item.finish" />
      <template v-if="child">
        <label class="field">目标 ACOS（%）
          <input :value="value" inputmode="decimal" pattern="[0-9]{1,4}(\.[0-9]{1,2})?" maxlength="7"
                 placeholder="留空取消单款目标" :disabled="saving"
                 @input="value=($event.target as HTMLInputElement).value.trim()" autofocus/>
        </label>
        <small class="muted">当前实际 ACOS {{ format('acos',item.metrics.acos) }}。保存后，超目标筛选会随之更新。</small>
      </template>
      <template v-else>
        <fieldset>
          <legend>当前品类 · {{ categoryLabel(item.category) }}</legend>
          <label v-for="(label,code) in categories" :key="code">
            <input type="radio" :value="code" v-model="value" :disabled="saving" /> {{ label }}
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
        <div v-else class="notice warning">修改会应用到整个父体，也会影响按品类授权的账号能看到的商品。</div>
      </template>
      <div v-if="issue" class="notice danger" role="alert">{{ issue }}</div>
      <div class="toolbar">
        <button type="button" :disabled="saving" @click="modal?.close()">取消</button>
        <button v-if="stale||outdated" class="btn primary" type="button" @click="emit('reload')">重新载入商品</button>
        <button v-else class="btn primary" :disabled="disabled">{{ saving?'正在保存…':'确认保存' }}</button>
      </div>
    </form>
  </dialog>
</template>
<style scoped>
fieldset{margin:0;border-radius:8px;border:1px solid var(--line);padding:10px}
fieldset label{display:inline-flex;align-items:center;gap:2px;cursor:pointer;margin-right:8px}
fieldset legend{color:var(--muted);font-size:12px}
.toolbar{justify-content:flex-end}
.impact{max-height:30vh;overflow:auto}
.impact p{margin-top:5px}
</style>
