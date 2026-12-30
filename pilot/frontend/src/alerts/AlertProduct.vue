<script setup lang="ts">
import { ref, watch } from 'vue'
import { can } from '../api'
import ThumbImage from '../ops/ThumbImage.vue'
import { categoryLabel } from '../products/metrics'
import type { AlertParent } from './model'

const props=defineProps<{asin:string;item?:AlertParent;pending?:boolean}>()
const missing=ref(false)
watch(()=>props.asin,()=>{missing.value=false})
</script>

<template>
  <span class="alert-product" :data-parent="asin">
    <span class="thumb">
      <ThumbImage v-if="item&&item.asin===asin&&can('matrix:read')&&!missing" :asin="asin" :size="44"
                  @unavailable="missing=true"/>
      <span v-else-if="!pending" class="muted">暂无图</span>
    </span>
    <span class="caption">
      <strong class="product-name" :title="item?.name||asin">{{item?.name|| (pending?'正在读取产品…':'暂无商品标题')}}</strong>
      <span class="meta">
        <span class="mono">{{asin}}</span>
        <template v-if="item">
          <span aria-hidden="true">·</span>
          <span class="badge">{{categoryLabel(item.category)}}</span>
          <span aria-hidden="true">·</span>
          <span class="children">{{item.child_count}} 个子体</span>
        </template>
      </span>
    </span>
  </span>
</template>

<style scoped>
.alert-product{display:flex;align-items:center;gap:11px;text-align:left;min-width:0;max-width:100%;flex:1 1 0}
.thumb{display:grid;place-items:center;width:46px;height:46px;flex:none;overflow:hidden;border:1px solid var(--line);
  border-radius:8px;background:var(--subtle)}
.thumb img{width:44px;height:44px;object-fit:contain}
.thumb .muted{font-size:11px;white-space:nowrap}
.caption{flex:1;min-width:0}
.product-name{font-size:13px;font-weight:600;color:var(--text);display:block;min-width:0;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis;line-height:1.6}
.meta{display:flex;align-items:center;gap:3px 6px;flex-wrap:wrap;color:var(--muted);
  font-size:12px;line-height:1.5;font-weight:400;margin-top:3px}
.meta>*{white-space:nowrap}
.meta .badge{padding:1px 6px}
</style>
