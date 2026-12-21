<template>
  <section class="quality-panel" aria-label="评分校准与质量检查">
    <el-empty v-if="!taskId" description="请先选择批改任务" />
    <template v-else>
      <div class="toolbar">
        <strong>评分校准与质量检查</strong>
        <el-button :icon="Refresh" :loading="loading" @click="load(null)">重新检查全部报告</el-button>
      </div>
      <p class="muted">以教师已确认成绩为参照，检查 AI 评分倾向与分项异常；不会更改 AI 分数或正式成绩。</p>
      <el-alert v-if="error" type="error" :title="error" :closable="false" show-icon />
      <div class="quality-controls">
        <label for="quality-tolerance">分差阈值（百分点）</label>
        <el-input-number id="quality-tolerance" v-model="tolerance" :min="0" :max="100" :precision="1" :disabled="loading" />
        <el-button type="primary" :icon="DataAnalysis" :loading="loading" :disabled="!selectedIds.length" @click="load(selectedIds)">分析所选 {{ selectedIds.length }} 份样本</el-button>
      </div>
      <p class="muted">分差 =（AI 分 − 教师分）÷ 满分 × 100。正值表示 AI 偏高，负值表示 AI 偏低。分项按各项满分归一化；阈值仅用于提示，不自动调分。</p>
      <template v-if="data">
        <el-descriptions :column="1" border>
          <el-descriptions-item label="当前范围">{{ data.task.course_name }} / {{ data.task.semester || '未填学期' }} / {{ data.task.class_name }} / {{ data.task.experiment_name }}</el-descriptions-item>
          <el-descriptions-item label="本次检查">{{ data.total_reports }} 份报告，可用 {{ data.eligible_reports }} 份；本次{{ data.sample_scope === 'all' ? '全部' : '所选' }}样本 {{ data.metrics.count }} 份，阈值 {{ data.tolerance }} 个百分点</el-descriptions-item>
        </el-descriptions>
        <el-alert v-for="warning in data.warnings" :key="warning" type="warning" :closable="false" :title="warning" show-icon />
        <el-table :data="[data.metrics]" border>
          <el-table-column label="平均偏差（百分点）"><template #default="{ row }">{{ number(row.bias) }}</template></el-table-column>
          <el-table-column label="平均绝对分差（百分点）"><template #default="{ row }">{{ number(row.mae) }}</template></el-table-column>
          <el-table-column label="阈值内比例"><template #default="{ row }">{{ row.within_tolerance_percent == null ? '-' : `${row.within_tolerance_percent}%` }}</template></el-table-column>
          <el-table-column prop="large_difference_count" label="总分分差超阈值（份）" />
        </el-table>
        <el-tabs v-model="detailTab">
          <el-tab-pane label="校准样本" name="samples">
            <el-input v-model="sampleSearch" class="sample-search" clearable placeholder="搜索学号、姓名或报告文件名" aria-label="搜索校准样本" />
            <el-table :key="tableVersion" :data="filteredSamples" row-key="id" border max-height="460" @selection-change="onSelection" empty-text="没有符合条件的报告">
              <el-table-column type="selection" width="48" reserve-selection :selectable="row => row.eligible && !loading" />
              <el-table-column prop="student_no" label="学号" width="125" />
              <el-table-column prop="student_name" label="姓名" width="90" />
              <el-table-column label="AI / 教师" width="125"><template #default="{ row }">{{ number(row.ai_total) }} / {{ number(row.teacher_total) }}</template></el-table-column>
              <el-table-column label="分差（百分点）" width="135"><template #default="{ row }">{{ number(row.normalized_difference) }}</template></el-table-column>
              <el-table-column label="本次纳入" width="95"><template #default="{ row }">{{ row.selected && row.eligible ? '是' : '否' }}</template></el-table-column>
              <el-table-column label="检查结果" min-width="260"><template #default="{ row }">{{ row.reason || row.flags.join('；') || '快照一致，分差未超阈值' }}</template></el-table-column>
            </el-table>
          </el-tab-pane>
          <el-tab-pane label="分项比较" name="items">
            <el-table :data="data.items" border empty-text="暂无可比较的评分项">
              <el-table-column prop="item_name" label="评分项" min-width="180" />
              <el-table-column prop="max_score" label="满分" width="80" />
              <el-table-column prop="count" label="样本数" width="90" />
              <el-table-column prop="bias" label="平均偏差（百分点）" min-width="150" />
              <el-table-column prop="mae" label="平均绝对分差" min-width="125" />
              <el-table-column prop="large_difference_count" label="超阈值份数" width="110" />
              <el-table-column prop="spec_version" label="评分项快照" width="145" />
            </el-table>
          </el-tab-pane>
          <el-tab-pane label="模型与版本分组" name="groups">
            <el-table :data="data.groups" border empty-text="暂无分组">
              <el-table-column prop="model" label="模型" min-width="140" />
              <el-table-column prop="prompt_version" label="Prompt 版本" min-width="130" />
              <el-table-column prop="scoring_mode" label="模式" width="90" />
              <el-table-column prop="spec_version" label="评分项快照" width="145" />
              <el-table-column prop="count" label="样本数" width="90" />
              <el-table-column prop="bias" label="平均偏差（百分点）" min-width="150" />
              <el-table-column prop="mae" label="平均绝对分差" min-width="125" />
            </el-table>
          </el-tab-pane>
          <el-tab-pane :label="`质量检查（${data.issues.length}）`" name="issues">
            <el-table :data="data.issues" border max-height="460" empty-text="本次检查未发现异常记录">
              <el-table-column prop="student_no" label="学号" width="125" />
              <el-table-column prop="student_name" label="姓名" width="90" />
              <el-table-column label="可用于比较" width="120"><template #default="{ row }">{{ row.excluded ? '否' : '是，需关注' }}</template></el-table-column>
              <el-table-column prop="reason" label="检查结果（当前任务全部报告）" min-width="300" />
            </el-table>
          </el-tab-pane>
        </el-tabs>
      </template>
      <div v-if="loading" class="muted" role="status"><el-icon class="is-loading"><Loading /></el-icon> 正在核对评分快照与分差…</div>
    </template>
  </section>
</template>
<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { DataAnalysis, Loading, Refresh } from '@element-plus/icons-vue'
import { api } from '@/api/client'
const props = defineProps({ taskId: { type: Number, default: null } })
const data = ref(null), loading = ref(false), error = ref(''), tolerance = ref(5), selectedIds = ref([]), tableVersion = ref(0), detailTab = ref('samples')
const sampleSearch = ref('')
const filteredSamples = computed(() => {
  const search = sampleSearch.value.trim().toLocaleLowerCase()
  return (data.value?.samples || []).filter(row => !search || [row.student_no, row.student_name, row.original_filename].some(value => String(value || '').toLocaleLowerCase().includes(search)))
})
let sequence = 0, disposed = false
function number(value) { return value == null ? '-' : Number(value).toFixed(2) }
function onSelection(rows) { selectedIds.value = rows.map(row => row.id) }
async function load(ids = null) {
  const id = props.taskId, current = ++sequence
  if (!id) return
  loading.value = true; error.value = ''
  try {
    const result = await api.getScoringQuality(id, tolerance.value ?? 5, ids === null ? null : [...ids])
    if (disposed || current !== sequence || props.taskId !== id) return
    data.value = result.data
    if (ids === null) { selectedIds.value = []; tableVersion.value++ }
  } catch (e) {
    if (!disposed && current === sequence) { data.value = null; error.value = e.userMessage || '检查失败，请重试。' }
  } finally { if (!disposed && current === sequence) loading.value = false }
}
watch(() => props.taskId, () => { ++sequence; data.value = null; selectedIds.value = []; sampleSearch.value = ''; loading.value = false; load() }, { immediate: true })
onBeforeUnmount(() => { disposed = true; ++sequence })
</script>
<style scoped>
.quality-panel { display: grid; gap: 16px; }
.quality-controls { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }
.sample-search { max-width: 420px; margin-bottom: 12px; }
</style>
