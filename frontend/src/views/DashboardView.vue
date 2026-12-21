<template>
  <div class="dashboard-page">
    <nav class="quick-actions" aria-label="工作台快捷入口">
      <el-button type="primary" :icon="Plus" @click="$router.push('/grading-tasks')">创建批改任务</el-button>
      <el-button :icon="Upload" @click="$router.push('/report-upload')">上传报告</el-button>
      <el-button :icon="EditPen" @click="$router.push('/review')">教师复核</el-button>
      <el-button :icon="Download" @click="$router.push('/export-analysis')">成绩导出</el-button>
    </nav>

    <section class="task-board" aria-labelledby="recent-tasks-title">
      <div class="toolbar">
        <div class="board-heading">
          <h2 id="recent-tasks-title">近期批改任务</h2>
          <el-tag type="info" effect="plain">进行中</el-tag>
        </div>
        <div class="board-actions">
          <el-button link type="primary" @click="$router.push({ path: '/grading-tasks', query: { tab: 'list' } })">全部任务</el-button>
          <el-tooltip content="刷新任务" placement="top">
            <el-button :icon="Refresh" :loading="taskBoardLoading" aria-label="刷新任务" @click="loadTaskBoard" />
          </el-tooltip>
        </div>
      </div>

      <el-alert v-if="taskBoardFailed" class="board-notice" type="warning" :closable="false" show-icon title="任务列表刷新失败，当前显示上次加载的数据。" />
      <el-table v-loading="taskBoardLoading" :data="taskBoardRows" row-key="id" border stripe empty-text="暂无进行中的批改任务">
        <el-table-column prop="task_name" label="批改任务" min-width="220" show-overflow-tooltip />
        <el-table-column label="课程与学期" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ row.course_name }} / {{ row.course_semester || '未填写学期' }}</template>
        </el-table-column>
        <el-table-column prop="class_name" label="教学班" width="120" show-overflow-tooltip />
        <el-table-column prop="experiment_name" label="实验任务" min-width="180" show-overflow-tooltip />
        <el-table-column label="报告/学生" width="100" align="center">
          <template #default="{ row }">{{ row.upload_count }} / {{ row.student_count }}</template>
        </el-table-column>
        <el-table-column prop="ai_done_count" label="AI 完成" width="90" align="center" />
        <el-table-column prop="reviewed_count" label="已复核" width="80" align="center" />
        <el-table-column label="操作" width="230" fixed="right">
          <template #default="{ row }">
            <div class="task-actions">
              <el-button link type="primary" @click="$router.push({ path: '/report-upload', query: { task_id: row.id, tab: 'upload' } })">上传</el-button>
              <el-button link type="primary" @click="$router.push({ path: '/report-parsing', query: { task_id: row.id, tab: 'batch' } })">解析</el-button>
              <el-button link type="primary" @click="$router.push({ path: '/ai-scoring', query: { task_id: row.id, tab: 'settings' } })">初评</el-button>
              <el-button link type="primary" @click="$router.push({ path: '/review', query: { task_id: row.id, tab: 'review' } })">复核</el-button>
              <el-button link type="primary" @click="$router.push({ path: '/export-analysis', query: { task_id: row.id, tab: 'overview' } })">成绩</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </section>

    <nav class="resource-links" aria-label="基础数据与设置">
      <router-link v-for="item in shortcuts" :key="item.path" :to="item.path">
        <el-icon><component :is="item.icon" /></el-icon>
        <span>{{ item.label }}</span>
      </router-link>
    </nav>

    <section class="runtime-section" aria-label="本地运行状态">
      <dl class="runtime-status">
        <div>
          <dt>服务</dt>
          <dd><el-tag :type="healthChecking ? 'info' : (health.ok ? 'success' : 'danger')" effect="light">{{ healthChecking ? '检查中' : (health.ok ? '已连接' : '未连接') }}</el-tag></dd>
        </div>
        <div>
          <dt>文档预览</dt>
          <dd>{{ previewStatus }}</dd>
        </div>
        <div>
          <dt>报告格式</dt>
          <dd>.doc / .docx / .pdf</dd>
        </div>
        <div>
          <dt>数据存储</dt>
          <dd><router-link to="/system-data">本地数据管理</router-link></dd>
        </div>
      </dl>
    </section>

    <el-alert type="info" show-icon :closable="false" title="AI 初评仅作为建议，最终成绩须由教师复核确认；发送给 AI 的报告内容应先脱敏。" />
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { Collection, Download, EditPen, Files, Plus, Refresh, Setting, Upload } from '@element-plus/icons-vue'
import { api } from '@/api/client'
import { isTaskActive } from '@/utils/taskStatus'

const health = reactive({ ok: false, converter: null })
const healthChecking = ref(true)
const taskBoardLoading = ref(false)
const taskBoardFailed = ref(false)
const taskBoardRows = ref([])
let boardSequence = 0
let disposed = false

const shortcuts = [
  { label: '基础数据', path: '/courses', icon: Collection },
  { label: '实验任务', path: '/experiments', icon: Files },
  { label: '评分标准', path: '/rubrics', icon: EditPen },
  { label: 'AI 初评', path: '/ai-scoring', icon: EditPen },
  { label: 'AI 配置', path: '/ai-config', icon: Setting }
]
const previewStatus = computed(() => {
  if (healthChecking.value) return '检查中'
  if (!health.ok || !health.converter) return '未检测'
  return health.converter.available ? 'PDF 预览可用' : 'HTML 降级预览'
})

async function loadTaskBoard() {
  const sequence = ++boardSequence
  taskBoardLoading.value = true
  taskBoardFailed.value = false
  try {
    const result = await api.listGradingTasks({ include_ended: false })
    if (disposed || sequence !== boardSequence) return
    if (result.ok === false) { taskBoardFailed.value = true; return }
    const activeTasks = (result.data || []).filter(isTaskActive).slice(0, 12)
    const rows = await Promise.all(activeTasks.map(async (task) => {
      const fallback = { ...task, student_count: '-', upload_count: '-', ai_done_count: '-', reviewed_count: '-' }
      try {
        const summary = await api.getTaskSummary(task.id)
        return summary.ok === false ? fallback : { ...fallback, ...(summary.data || {}), id: task.id }
      } catch {
        return fallback
      }
    }))
    if (!disposed && sequence === boardSequence) taskBoardRows.value = rows
  } catch {
    if (!disposed && sequence === boardSequence) taskBoardFailed.value = true
  } finally {
    if (!disposed && sequence === boardSequence) taskBoardLoading.value = false
  }
}

async function loadHealth() {
  try {
    const result = await api.health()
    if (disposed) return
    health.ok = Boolean(result.ok)
    health.converter = result.docx_preview_converter || result.data?.docx_preview_converter || null
  } catch {
    if (!disposed) { health.ok = false; health.converter = null }
  } finally {
    if (!disposed) healthChecking.value = false
  }
}

onMounted(() => { loadTaskBoard(); loadHealth() })
onUnmounted(() => { disposed = true; boardSequence++ })
</script>

<style scoped>
.dashboard-page { display: flex; flex-direction: column; gap: 18px; min-width: 0; max-width: 100%; }
.quick-actions { display: flex; flex-wrap: wrap; gap: 10px; }
.quick-actions .el-button + .el-button { margin-left: 0; }
.task-board { min-width: 0; padding: 16px 0; border-block: 1px solid var(--border); }
.board-heading, .board-actions { display: flex; align-items: center; gap: 12px; }
.board-heading h2 { margin: 0; color: var(--text-main); font-size: 16px; font-weight: 600; }
.board-notice { margin-bottom: 12px; }
.task-actions { display: flex; align-items: center; gap: 10px; }
.task-actions .el-button { margin: 0; padding: 3px 0; font-size: 13px; }
.resource-links { display: flex; flex-wrap: wrap; gap: 12px 24px; }
.resource-links a { display: inline-flex; align-items: center; gap: 8px; color: var(--primary-dark); font-size: 14px; text-decoration: none; }
.resource-links a:hover { text-decoration: underline; }
.runtime-section { padding-top: 14px; border-top: 1px solid var(--border); }
.runtime-status { display: flex; flex-wrap: wrap; gap: 12px 28px; margin: 0; font-size: 13px; }
.runtime-status > div { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.runtime-status dt { color: var(--text-muted); }
.runtime-status dd { margin: 0; color: var(--text-main); overflow-wrap: anywhere; }
.runtime-status a { color: var(--primary-dark); }
@media (max-width: 600px) {
  .dashboard-page { gap: 14px; }
  .quick-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .quick-actions .el-button { min-width: 0; padding-inline: 8px; }
  .runtime-status { flex-direction: column; gap: 10px; }
}
</style>
