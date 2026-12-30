<script setup lang="ts">
import { levels,tones,type Incident } from './model'
import { showIncident } from './overlay'
defineProps<{item?:Incident;locked?:boolean}>()
</script>
<template>
  <button v-if="item" type="button" class="badge alert-chip" :class="tones[item.severity]"
          :disabled="locked" :title="item.title" :aria-label="levels[item.severity]+' · '+item.title"
          @click.stop="showIncident(item.public_id)">
    {{levels[item.severity]}} · {{item.title}}
  </button>
</template>
<style scoped>
.alert-chip{display:block;min-height:20px;max-width:160px;text-overflow:ellipsis;white-space:nowrap;overflow:hidden;
 text-align:left;border:0;font-size:11px;line-height:1.45;padding:2px 7px;margin-top:4px}
.alert-chip:hover:enabled{outline:1px solid currentColor}
@media(max-width:1350px){.alert-chip{max-width:130px}}
</style>
