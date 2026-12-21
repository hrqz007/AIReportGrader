<template>
  <section class="maintenance-panel" aria-label="日常自动备份" v-loading="loading">
    <el-alert type="info" show-icon :closable="false" title="系统运行期间，每个本地日期最多自动生成一份有变化的备份；批改或恢复期间会延后。关机或关闭系统后不会运行。" />
    <el-alert v-if="error || status.last_error" type="error" show-icon :closable="false" :title="error || status.last_error" />
    <el-form label-position="top" :disabled="!loaded || busy || saving" @submit.prevent="save">
      <div class="settings-grid">
        <el-form-item label="日常自动备份"><el-switch v-model="form.enabled" active-text="启用" inactive-text="关闭" /></el-form-item>
        <el-form-item label="保留最近份数（当前备份位置）"><el-input-number v-model="form.retention" :min="1" :max="90" :precision="0" /></el-form-item>
        <el-form-item label="备份位置（留空使用默认目录）" class="full-width"><el-input v-model="form.directory" clearable placeholder="例如 D:\教学备份" /></el-form-item>
        <el-form-item class="full-width"><el-checkbox v-model="form.include_api_keys">在备份中包含 AI API Key</el-checkbox></el-form-item>
      </div>
      <p class="muted">备份包含学生名单和报告，不适合直接分享。默认不包含密钥，恢复后需重新配置；同一磁盘的备份不能防止磁盘损坏。</p>
      <div class="action-row">
        <el-button type="primary" :icon="Check" :loading="saving" native-type="submit">保存设置</el-button>
        <el-button :icon="Refresh" :loading="busy || requesting" :disabled="!loaded || saving || dirty" @click="run">立即备份</el-button>
        <span v-if="dirty" class="muted">有未保存设置</span>
      </div>
    </el-form>
    <InlineActionNotice :notice="actionNotice" @clear="clearNotice" />
    <el-descriptions :column="1" border>
      <el-descriptions-item label="实际保存目录"><span class="file-path">{{ status.resolved_directory || '-' }}</span></el-descriptions-item>
      <el-descriptions-item label="最近成功">{{ time(status.last_success) }}</el-descriptions-item>
      <el-descriptions-item label="最近尝试">{{ time(status.last_attempt) }}</el-descriptions-item>
      <el-descriptions-item label="当前状态"><el-icon v-if="busy" class="is-loading"><Loading /></el-icon> {{ status.message || '-' }}</el-descriptions-item>
    </el-descriptions>
    <h3>日常备份记录</h3>
    <el-table :data="history" border max-height="360" empty-text="尚无日常备份">
      <el-table-column label="成功时间" width="190"><template #default="{ row }">{{ time(row.created_at) }}</template></el-table-column>
      <el-table-column label="大小" width="110"><template #default="{ row }">{{ (row.bytes / 1024 ** 2).toFixed(1) }} MiB</template></el-table-column>
      <el-table-column label="含密钥" width="85"><template #default="{ row }">{{ row.include_api_keys ? '是' : '否' }}</template></el-table-column>
      <el-table-column prop="path" label="备份文件路径" min-width="320"><template #default="{ row }"><span class="file-path">{{ row.path }}</span></template></el-table-column>
    </el-table>
    <p class="muted">自动清理只针对当前目录中本功能记录的日常备份，不删除手动备份或恢复、清空前的安全备份。恢复时可在“恢复导入”中选择上述 ZIP 文件。</p>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { Check, Loading, Refresh } from '@element-plus/icons-vue'
import { api } from '@/api/client'
import InlineActionNotice from './InlineActionNotice.vue'
import { useActionNotice } from '@/composables/useActionNotice'
const status = ref({})
const form = reactive({ enabled: true, retention: 7, directory: '', include_api_keys: false })
const loading = ref(true), loaded = ref(false), saving = ref(false), requesting = ref(false), error = ref('')
const baseline = ref('')
const dirty = computed(() => JSON.stringify(form) !== baseline.value)
const busy = computed(() => status.value.state === 'running' || status.value.pending)
const history = computed(() => [...(status.value.history || [])].reverse())
const { actionNotice, showNotice, clearNotice } = useActionNotice()
let disposed = false, timer
function time(value) { return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '尚无记录' }
function setForm(value) {
  for (const key of Object.keys(form)) form[key] = value[key] ?? form[key]
  baseline.value = JSON.stringify(form)
}
async function poll() {
  try {
    const result = await api.getAutomaticBackup()
    if (disposed) return
    status.value = result.data
    if (!loaded.value) setForm(result.data)
    loaded.value = Boolean(result.data.resolved_directory)
    error.value = ''
  } catch (e) { if (!disposed) error.value = e.userMessage || '无法读取自动备份状态。' }
  finally {
    if (!disposed) { loading.value = false; timer = setTimeout(poll, busy.value ? 1500 : 5000) }
  }
}
async function save() {
  saving.value = true
  try {
    const result = await api.saveAutomaticBackup({ ...form })
    if (disposed) return
    status.value = result.data; setForm(result.data)
    showNotice('success', '日常备份设置已保存。')
  } catch (e) { if (!disposed) showNotice('error', e.userMessage || '保存失败。') }
  finally { saving.value = false }
}
async function run() {
  requesting.value = true
  try {
    const result = await api.runAutomaticBackup()
    if (!disposed) { status.value = result.data; showNotice('info', '已请求备份；完成状态和保存路径将在下方更新。') }
  } catch (e) { if (!disposed) showNotice('error', e.userMessage || '备份请求失败。') }
  finally { requesting.value = false }
}
onMounted(poll)
onBeforeUnmount(() => { disposed = true; clearTimeout(timer) })
</script>

<style scoped>
.maintenance-panel { display: grid; gap: 16px; }
.settings-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.full-width { grid-column: 1 / -1; }
.action-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.file-path { overflow-wrap: anywhere; user-select: text; }
h3 { margin: 8px 0 0; font-size: 16px; }
@media(max-width: 650px) { .settings-grid { grid-template-columns: minmax(0, 1fr); } }
</style>
