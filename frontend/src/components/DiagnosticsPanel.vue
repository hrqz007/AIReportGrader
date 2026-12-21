<template>
  <section class="diagnostics-panel" aria-label="运行诊断">
    <div class="toolbar">
      <strong>本机运行检查</strong>
      <div>
        <el-button type="primary" :icon="Monitor" :loading="starting || result.state === 'running'" @click="run">一键运行诊断</el-button>
        <el-button :icon="Download" :loading="downloading" :disabled="result.state !== 'completed' || starting" @click="download">下载诊断包</el-button>
      </div>
    </div>
    <p class="muted">只检查本机环境、数据库完整性、目录权限及文档转换能力，不修改教学数据，不调用外部 AI。文档转换检查最长约 60 秒。</p>
    <el-alert v-if="error" type="error" :closable="false" :title="error" show-icon />
    <el-alert v-else :type="result.errors || result.state === 'failed' ? 'error' : result.warnings ? 'warning' : 'info'" :closable="false" :title="result.message || '尚未运行诊断。'" show-icon />
    <div v-if="result.state === 'completed'" class="result-summary">
      <el-tag type="success">通过 {{ result.passed }}</el-tag><el-tag type="warning">需关注 {{ result.warnings }}</el-tag><el-tag type="danger">异常 {{ result.errors }}</el-tag>
      <span class="muted">{{ new Date(result.created_at).toLocaleString('zh-CN', { hour12: false }) }}</span>
    </div>
    <InlineActionNotice :notice="actionNotice" @clear="clearNotice" />
    <el-table :data="result.checks || []" border empty-text="尚无检查结果" v-loading="result.state === 'running'">
      <el-table-column prop="label" label="检查项" min-width="130" />
      <el-table-column label="结果" width="100"><template #default="{ row }"><el-tag :type="types[row.status]">{{ labels[row.status] }}</el-tag></template></el-table-column>
      <el-table-column prop="detail" label="检查详情" min-width="230" />
      <el-table-column prop="action" label="处理建议" min-width="260" />
    </el-table>
    <p class="muted">诊断包仅含版本、检查项和状态，不包含 API Key、学生信息、报告正文、原始日志、用户名及完整本机路径。诊断不能替代真实报告的人工验收。</p>
  </section>
</template>
<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { Download, Monitor } from '@element-plus/icons-vue'
import { api } from '@/api/client'
import InlineActionNotice from './InlineActionNotice.vue'
import { useActionNotice } from '@/composables/useActionNotice'
const { actionNotice, showNotice, clearNotice } = useActionNotice()
const result = ref({}), starting = ref(false), downloading = ref(false), error = ref('')
const types = { pass: 'success', warning: 'warning', error: 'danger' }
const labels = { pass: '通过', warning: '需关注', error: '异常' }
let timer, disposed = false, sequence = 0
function schedule() { if (!disposed && result.value.state === 'running') timer = setTimeout(load, 1500) }
async function load() {
  const current = ++sequence
  try { const response = await api.getDiagnostics(); if (!disposed && current === sequence) { result.value = response.data; error.value = '' } }
  catch (e) { if (!disposed && current === sequence) error.value = e.userMessage || '无法获取诊断状态。' }
  finally { if (current === sequence) schedule() }
}
async function run() {
  clearTimeout(timer); ++sequence; starting.value = true; error.value = ''
  try { const response = await api.runDiagnostics(); if (!disposed) result.value = response.data }
  catch (e) { if (!disposed) error.value = e.userMessage || '无法启动诊断。' }
  finally { starting.value = false; schedule() }
}
async function download() {
  downloading.value = true
  try {
    const blob = await api.downloadDiagnostics()
    if (disposed) return
    const url = URL.createObjectURL(blob), link = document.createElement('a')
    link.href = url; link.download = 'AIGRADER_diagnostics.zip'
    document.body.appendChild(link); link.click(); link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    showNotice('info', '已请求下载诊断包，请在浏览器下载栏确认。')
  } catch (e) { if (!disposed) error.value = e.userMessage || '下载失败。' }
  finally { downloading.value = false }
}
onMounted(load)
onBeforeUnmount(() => { disposed = true; ++sequence; clearTimeout(timer) })
</script>
<style scoped>
.diagnostics-panel { display: grid; gap: 16px; }
.result-summary { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; }
</style>
