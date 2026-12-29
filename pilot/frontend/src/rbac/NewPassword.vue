<script setup lang="ts">
import { computed, onBeforeUnmount,ref } from 'vue'
const props=defineProps<{username:string;disabled?:boolean}>()
const password=defineModel<string>({required:true})
const confirm=ref('')
const invalid=computed(()=>{
  if(!password.value)return ''
  if(!password.value.trim()||Array.from(password.value).length<12)return '请输入 12 至 128 个字符，不能全为空格。'
  if(password.value.trim().toLowerCase()===props.username.toLowerCase())return '密码不能与登录账号相同。'
  if(confirm.value&&confirm.value!==password.value)return '两次输入的密码不一致。'
  return ''
})
const valid=computed(()=>!!password.value&&!!confirm.value&&!invalid.value)
defineExpose({valid,dirty:computed(()=>!!(confirm.value||password.value))})
onBeforeUnmount(()=>{password.value='';confirm.value=''})
</script>
<template>
  <div>
    <div class="rb-grid">
      <label class="field">新密码
        <input v-model="password" name="password" type="password" required minlength="12" maxlength="128"
               :disabled="disabled" autocomplete="new-password" placeholder="12 至 128 个字符"/>
      </label>
      <label class="field">确认新密码
        <input v-model="confirm" name="confirm" type="password" required minlength="12" maxlength="128"
               :disabled="disabled" autocomplete="new-password" placeholder="再次输入新密码"/>
      </label>
    </div>
    <p v-if="invalid" role="status">{{invalid}}</p>
  </div>
</template>
<style scoped>
p{margin-top:5px;color:var(--warning);font-size:12px}
</style>
