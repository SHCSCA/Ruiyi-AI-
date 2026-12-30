<script setup lang="ts">
import { computed, ref } from 'vue'
import SegmentedControl from '../../components/SegmentedControl.vue'

const props=defineProps<{summary:boolean; instant:boolean; morning:boolean; sendEmpty:boolean}>()
const current=ref('instant')
const tabs=computed(()=>[
  {value:'instant',label:'即时提醒',disabled:!props.instant},
  {value:'morning',label:'每日晨报',disabled:!props.morning},
])
const instantView=computed(()=>!props.morning||props.instant&&current.value==='instant')
</script>
<template>
  <aside class="preview" aria-label="消息预览" data-message-preview>
    <div class="panel-head">
      <h3>消息预览</h3><span class="muted">示例内容</span>
    </div>
    <SegmentedControl v-model="current" v-if="instant&&morning" :options="tabs" label="选择消息示例"/>
    <div class="message" :key="String(instantView)+summary">
      <div class="sender"><span class="mark" aria-hidden="true">锐</span>锐一 · 广告提醒</div>
      <div class="bubble">
        <template v-if="!instant&&!morning">
          <strong>暂未选择通知类型</strong>
          <p>打开即时提醒或晨报，即可预览消息。</p>
        </template>
        <template v-else-if="instantView">
          <strong>{{summary?'已达到日预算':'锐一工作台'}}</strong>
          <p v-if="summary">瀑布龙头 · 精准推广活动 · 今日已花费 20.11 美元 · 日预算 20 美元</p>
          <p v-else>有一项紧急异常待处理，请登录查看。</p>
          <span class="link">打开工作台 ›</span>
        </template>
        <template v-else>
          <strong>{{summary?'锐一早报':'锐一工作台'}}</strong>
          <p v-if="summary">紧急 1 项，一般 2 项，起量好词 1 项，数据待同步 1 项。相关判断已暂缓。</p>
          <p v-else>今日预警摘要已更新，请登录查看。</p>
          <span class="link">打开工作台 ›</span>
        </template>
      </div>
    </div>
    <p v-if="instant||morning" class="muted">
      {{summary?'个人摘要可显示产品、活动及关键数值。':'仅提示异常情况，商品、活动和金额留在工作台。'}}
      <template v-if="!instantView">{{sendEmpty?'没有异常时也会报平安。':'数据齐全且没有异常时不发晨报。'}}</template>
    </p>
  </aside>
</template>
<style scoped>
.preview{min-width:0;padding:18px;border-radius:12px;background:var(--subtle);border:1px solid var(--line);
  display:flex;flex-direction:column;align-items:flex-start;gap:12px}
.preview .panel-head{margin:0;width:100%}
.message{width:100%;animation:surface-in var(--fast)}
.sender{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:12px}
.mark{display:grid;place-items:center;height:26px;width:26px;border-radius:8px;
  color:var(--accent);background:var(--tint);border:1px solid var(--aqua);font-weight:700}
.bubble{padding:14px 16px;margin:9px 0 0 12px;background:var(--surface);border:1px solid var(--line);
  border-radius:4px 13px 13px;color:var(--secondary);box-shadow:var(--shadow)}
.bubble strong{color:var(--text);font-size:14px}
.bubble p{margin-top:6px;line-height:1.8}
.link{display:block;border-top:1px solid var(--line);padding-top:9px;margin-top:12px;color:var(--accent)}
</style>
