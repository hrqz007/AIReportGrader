<template>
  <el-alert v-if="message" class="backup-alert" :type="status.state === 'running' ? 'info' : 'warning'" :closable="false" show-icon>
    <template #title>{{ message }} <router-link to="/system-data?tab=automatic">查看日常自动备份</router-link></template>
  </el-alert>
</template>
<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '@/api/client'
const status = ref({})
const message = computed(() => status.value.state === 'running' ? '正在生成日常备份，暂时保护业务数据，请稍候。' : status.value.last_error || status.value.state === 'error' ? '日常自动备份存在异常，最近数据可能尚未备份。' : '')
let timer, disposed = false
async function poll() {
  try { const result = await api.getAutomaticBackup(); if (!disposed) status.value = result.data }
  catch { /* Global API errors are suppressed for this background status probe. */ }
  finally { if (!disposed) timer = setTimeout(poll, status.value.state === 'running' ? 2000 : 15000) }
}
onMounted(poll)
onBeforeUnmount(() => { disposed = true; clearTimeout(timer) })
</script>
<style scoped>
.backup-alert { margin-bottom: 16px; }
a { color: #075985; text-decoration: underline; margin-left: 8px; }
</style>
