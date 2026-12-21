<template>
  <div class="stack">
    <el-alert
      type="warning"
      :closable="false"
      show-icon
      title="AI 建议分不作为最终成绩。教师确认分才用于成绩导出，教师应结合原报告、截图和评分标准进行复核。"
    />
    <TaskFlowNav
      :task-id="selectedTask?.id"
      :task-name="selectedTask?.task_name"
      current="review"
    />
    <InlineActionNotice v-if="!detail" :notice="actionNotice" @clear="clearNotice" />

    <el-tabs v-model="activeTab" class="function-tabs">
      <el-tab-pane label="选择批改任务" name="select">
        <GradingTaskSelectPanel
          description="先按学期、课程、教学班和实验任务筛选，再选择需要教师复核的批改任务。默认只显示进行中的任务。"
          :initial-task-id="route.query.task_id"
          :disabled="isMutating || confirmingChange"
          :before-change="beforeTaskChange"
          @change="selectTask"
        />
      </el-tab-pane>

      <el-tab-pane label="复核进度" name="progress">
    <el-empty v-if="!selectedTask" description="请先选择批改任务后查看复核进度。" />
    <el-card v-else class="page-card">
      <template #header>
        <div class="toolbar">
          <div>
            <strong>复核进度</strong>
            <div class="muted">确认最终成绩后，系统会自动刷新列表并进入下一份未复核报告。</div>
          </div>
        </div>
      </template>

      <div class="summary-grid">
        <div class="review-metric">
          <span>可复核报告</span>
          <strong>{{ reviewSummary.total }}</strong>
        </div>
        <div class="review-metric success">
          <span>AI 初评完成</span>
          <strong>{{ reviewSummary.ai_done }}</strong>
        </div>
        <div class="review-metric warning">
          <span>待复核</span>
          <strong>{{ reviewSummary.pending }}</strong>
        </div>
        <div class="review-metric success">
          <span>已复核</span>
          <strong>{{ reviewSummary.reviewed }}</strong>
        </div>
        <div class="review-metric">
          <span>教师平均分</span>
          <strong>{{ reviewSummary.average ?? '-' }}</strong>
        </div>
      </div>
    </el-card>
      </el-tab-pane>

      <el-tab-pane label="提交列表" name="submissions">
    <el-empty v-if="!selectedTask" description="请先选择批改任务后查看提交列表。" />
    <el-card v-else class="page-card">
      <template #header>
        <div class="toolbar">
          <div>
            <strong>提交列表</strong>
            <div class="muted">默认显示未复核报告。点击任意行即可切换当前复核对象。</div>
          </div>
          <div class="filter-row">
            <el-select :model-value="reviewStatusFilter" :disabled="isMutating || confirmingChange" aria-label="复核状态" style="width: 160px" @update:model-value="loadAndSelectFirst">
              <el-option label="未复核" value="未复核" />
              <el-option label="已复核" value="已复核" />
              <el-option label="全部" value="全部" />
            </el-select>
            <el-button :icon="Refresh" :loading="loadingReviewRows" :disabled="isMutating || confirmingChange" @click="loadAndSelectFirst()">刷新列表</el-button>
          </div>
        </div>
      </template>

      <el-table
        v-loading="loadingReviewRows"
        :data="reviewRows"
        row-key="id"
        :row-class-name="({ row }) => row.id === detail?.submission.id ? 'is-selected-row' : ''"
        border
        stripe
        empty-text="当前筛选条件下暂无报告"
        @row-click="selectSubmission"
      >
        <el-table-column prop="student_no" label="学号" width="125" show-overflow-tooltip />
        <el-table-column prop="student_name" label="姓名" width="100" show-overflow-tooltip />
        <el-table-column prop="anonymous_id" label="匿名编号" width="105" />
        <el-table-column prop="original_filename" label="文件名" min-width="220" show-overflow-tooltip />
        <el-table-column label="AI 状态" width="120">
          <template #default="{ row }">
            <el-tag :type="aiTagType(row.ai_status)">{{ row.ai_status || '未初评' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="AI 建议总分" width="120">
          <template #default="{ row }">{{ formatScore(row.ai_total_score) }}</template>
        </el-table-column>
        <el-table-column label="教师确认总分" width="130">
          <template #default="{ row }">{{ row.review_status === '已复核' ? formatScore(row.final_teacher_total_score) : '未确认' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="76" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" :disabled="isMutating || confirmingChange" :aria-label="`复核 ${row.student_name || row.anonymous_id}`" @click.stop="selectSubmission(row)">复核</el-button>
          </template>
        </el-table-column>
        <el-table-column label="复核状态" width="110">
          <template #default="{ row }">
            <el-tag :type="row.review_status === '已复核' ? 'success' : 'warning'">{{ row.review_status || '未复核' }}</el-tag>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
      </el-tab-pane>

      <el-tab-pane v-loading="loadingDetail" label="评分复核" name="review">
    <el-empty v-if="!detail" description="请先在提交列表中选择一份报告。" />
    <el-card v-else class="page-card">
      <template #header>
        <div class="toolbar">
          <div>
            <strong>当前报告：{{ detail.submission.student_no || '-' }} | {{ detail.submission.student_name || '-' }}</strong>
            <div class="muted">{{ detail.submission.original_filename }}</div>
          </div>
          <el-tag v-if="hasPendingEdits" type="warning">有未保存修改</el-tag>
        </div>
      </template>

      <el-alert v-if="refreshRequired" class="mb" type="warning" :closable="false" show-icon title="需要刷新报告版本后才能继续保存或重置。">
        <el-button :icon="Refresh" :disabled="controlsDisabled" @click="refreshCurrentDetail">刷新当前报告</el-button>
      </el-alert>

      <div class="material-panel">
        <div class="section-head">
          <div>
            <div class="panel-title">报告原文</div>
            <div class="muted">先核对学生提交材料，再在下方逐项确认教师分。</div>
          </div>
          <el-button class="review-outline-button" @click="downloadOriginalReport">下载原始报告</el-button>
        </div>
        <el-alert
          class="mb"
          type="warning"
          :closable="false"
          show-icon
          title="PDF 报告直接预览；Word 报告优先使用内置 LibreOffice 转换，无需安装 Microsoft Word。转换不可用时使用兼容预览，版式以原始报告为准。"
        />
        <el-tabs class="material-tabs">
          <el-tab-pane label="报告原文">
            <iframe class="word-preview-frame" title="当前报告原始文档预览" :src="api.reviewOriginalPreviewUrl(detail.submission.id)" />
          </el-tab-pane>
          <el-tab-pane label="原始解析文本">
            <pre class="text-preview">{{ previewText(detail.submission.plain_text) }}</pre>
          </el-tab-pane>
          <el-tab-pane label="报告截图">
            <el-empty v-if="!detail.image_paths?.length" description="未提取到图片" />
            <div v-else class="review-image-grid">
              <div v-for="(path, index) in detail.image_paths" :key="path" class="review-image-card">
                <el-image :src="reviewImageUrls[index]" fit="contain" :preview-src-list="reviewImageUrls" />
                <div class="image-caption">截图 {{ index + 1 }}</div>
              </div>
            </div>
          </el-tab-pane>
          <el-tab-pane label="脱敏文本">
            <pre class="text-preview">{{ previewText(detail.submission.anonymized_text) }}</pre>
          </el-tab-pane>
          <el-tab-pane label="敏感检测">
            <pre class="text-preview">{{ JSON.stringify(detail.detected_flags || {}, null, 2) }}</pre>
          </el-tab-pane>
        </el-tabs>
      </div>

      <div class="score-panel">
        <div class="section-head">
          <div>
            <div class="panel-title">分项评分复核</div>
            <div class="muted">教师确认分可在总览表快速修改，也可在评分项详情中逐项核对。备注为可选项。</div>
          </div>
          <div class="button-row no-margin">
            <el-button class="review-outline-button" :loading="initializing" :disabled="controlsDisabled || refreshRequired" @click="initFromAI(false)">用 AI 建议分初始化</el-button>
            <el-button class="review-outline-button" :loading="initializing" :disabled="controlsDisabled || refreshRequired" @click="initFromAI(true)">重置为 AI 建议分</el-button>
          </div>
        </div>

        <el-alert
          v-if="invalidScoreRows.length"
          class="mb"
          type="error"
          :closable="false"
          show-icon
          :title="`请填写 0 到该项满分之间的有效分数：${invalidScoreRows.join('；')}`"
        />

        <div class="quick-review-block">
          <div class="quick-review-title">
            <span>评分总览与快速改分</span>
            <strong>当前报告：{{ detail.submission.student_no || '未匹配学号' }} | {{ detail.submission.student_name || '未匹配姓名' }}</strong>
          </div>
          <el-table :key="detail.submission.id" :data="scoreRows" row-key="rubric_item_id" border stripe empty-text="暂无 AI 分项建议分，请先完成 AI 初评。">
            <el-table-column type="index" label="序号" width="70" />
            <el-table-column prop="item_name" label="评分项" min-width="210" show-overflow-tooltip />
            <el-table-column label="满分" width="90">
              <template #default="{ row }">{{ formatPlainScore(row.max_score) }}</template>
            </el-table-column>
            <el-table-column label="AI 建议分" width="115">
              <template #default="{ row }">{{ formatPlainScore(row.ai_score) }}</template>
            </el-table-column>
            <el-table-column label="教师确认分" width="170">
              <template #default="{ row }">
                <el-input-number
                  :key="`${detail.submission.id}:${row.rubric_item_id}`"
                  v-model="row.teacher_score"
                  :disabled="controlsDisabled || refreshRequired"
                  :aria-label="`${row.item_name}教师确认分`"
                  :min="0"
                  :max="row.max_score"
                  :step="0.5"
                  controls-position="right"
                  style="width: 138px"
                />
              </template>
            </el-table-column>
            <el-table-column label="教师备注（可选）" min-width="220">
              <template #default="{ row }">
                <el-input v-model="row.teacher_comment" :disabled="controlsDisabled || refreshRequired" :aria-label="`${row.item_name}教师备注`" placeholder="可选：说明改分原因" />
              </template>
            </el-table-column>
            <el-table-column prop="confidence" label="置信度" width="90" />
            <el-table-column label="重点复核" width="100">
              <template #default="{ row }">{{ row.need_teacher_review || row.confidence === '低' ? '是' : '否' }}</template>
            </el-table-column>
          </el-table>
          <div class="score-total-row">
            <span>总分</span>
            <span>满分：{{ totalMaxScore.toFixed(2) }}</span>
            <span>AI 建议总分：{{ aiTotal.toFixed(2) }}</span>
            <strong>教师确认总分：{{ teacherTotal.toFixed(2) }}</strong>
            <span>人与 AI 评分差值：{{ (teacherTotal - aiTotal).toFixed(2) }}</span>
          </div>
        </div>

        <div v-if="activeScoreRow" class="score-detail-block">
          <div class="detail-title-row">
            <div>
              <div class="panel-title">评分项详情</div>
              <div class="muted">逐项查看 AI 扣分依据，结合报告原文、截图和评分标准确认。</div>
            </div>
            <div class="current-report-chip">当前报告：{{ detail.submission.student_no || '未匹配学号' }} | {{ detail.submission.student_name || '未匹配姓名' }}</div>
          </div>

          <el-tabs v-model="activeScoreTab" class="score-item-tabs">
            <el-tab-pane
              v-for="(row, index) in scoreRows"
              :key="row.rubric_item_id || index"
              :name="String(index)"
              :label="`${index + 1}. ${shortLabel(row.item_name)}${row.need_teacher_review || row.confidence === '低' ? '*' : ''}`"
            />
          </el-tabs>

          <div class="score-detail-card">
            <div class="score-detail-header">
              <div>
                <strong>{{ Number(activeScoreTab) + 1 }}. {{ activeScoreRow.item_name }}</strong>
                <div class="muted">满分 {{ formatPlainScore(activeScoreRow.max_score) }} 分；AI 建议 {{ formatPlainScore(activeScoreRow.ai_score) }} 分</div>
              </div>
              <div class="tag-row">
                <el-tag :type="activeScoreRow.need_teacher_review || activeScoreRow.confidence === '低' ? 'warning' : 'info'">
                  {{ activeScoreRow.need_teacher_review || activeScoreRow.confidence === '低' ? '需重点复核' : '常规复核' }}
                </el-tag>
                <el-tag type="primary">置信度：{{ activeScoreRow.confidence || '未提供' }}</el-tag>
              </div>
            </div>

            <el-row :gutter="18" class="score-detail-main">
              <el-col :xs="24" :lg="8">
                <div class="ai-reason-card">
                  <div class="small-title">AI 建议与扣分原因</div>
                  <p>{{ activeScoreRow.deduction_reason || 'AI 未提供扣分原因。' }}</p>
                </div>
              </el-col>
              <el-col :xs="24" :lg="8">
                <div class="max-score-line">本项满分：{{ formatPlainScore(activeScoreRow.max_score) }} 分</div>
                <el-form label-position="top">
                  <el-form-item label="教师确认分">
                    <el-input-number
                      :key="`${detail.submission.id}:${activeScoreRow.rubric_item_id}`"
                      v-model="activeScoreRow.teacher_score"
                      :disabled="controlsDisabled || refreshRequired"
                      :min="0"
                      :max="activeScoreRow.max_score"
                      :step="0.5"
                      controls-position="right"
                      style="width: 100%"
                    />
                  </el-form-item>
                  <el-form-item label="教师备注 / 修改原因（可选）">
                    <el-input v-model="activeScoreRow.teacher_comment" :disabled="controlsDisabled || refreshRequired" type="textarea" :rows="4" placeholder="可选：说明改分原因" />
                  </el-form-item>
                  <el-button class="review-primary-button" type="primary" :loading="savingItem" :disabled="!canSave" style="width: 100%" @click="confirmCurrentItem">确认本项</el-button>
                </el-form>
              </el-col>
              <el-col :xs="24" :lg="8">
                <el-alert
                  :type="activeScoreRow.need_teacher_review || activeScoreRow.confidence === '低' ? 'warning' : 'info'"
                  :closable="false"
                  :title="activeScoreRow.need_teacher_review || activeScoreRow.confidence === '低'
                    ? '该项建议重点复核。请结合上方原始报告预览、报告截图和评分标准确认。'
                    : '如 AI 建议分合理，可直接保留教师确认分。'"
                />
                <el-alert
                  v-if="Number(activeScoreRow.teacher_score || 0) !== Number(activeScoreRow.ai_score || 0)"
                  class="mt"
                  type="info"
                  :closable="false"
                  title="当前教师确认分与 AI 建议分不同，建议填写修改原因。"
                />
                <el-button class="next-item-btn review-outline-button" :disabled="controlsDisabled || Number(activeScoreTab) >= scoreRows.length - 1" @click="nextScoreItem">下一项</el-button>
              </el-col>
            </el-row>
          </div>
        </div>

        <el-input
          v-model="overallComment"
          :disabled="controlsDisabled || refreshRequired"
          aria-label="教师总评或复核备注"
          class="mt"
          type="textarea"
          :rows="4"
          placeholder="教师总评 / 复核备注（可选）"
        />

        <InlineActionNotice :notice="actionNotice" @clear="clearNotice" />

        <div class="button-row">
          <el-button type="primary" :loading="savingFinal" :disabled="!canSave" @click="confirmFinal">
            确认最终成绩并进入下一份
          </el-button>
          <el-button class="review-outline-button" :loading="savingDraft" :disabled="!canSave" @click="saveDraft">暂存复核分</el-button>
          <el-button class="review-outline-button" :loading="resetting" :disabled="controlsDisabled || refreshRequired" @click="resetCurrentReview">重置复核状态</el-button>
        </div>
      </div>
    </el-card>
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute } from 'vue-router'
import { ElMessageBox } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { api } from '@/api/client'
import InlineActionNotice from '@/components/InlineActionNotice.vue'
import GradingTaskSelectPanel from '@/components/GradingTaskSelectPanel.vue'
import TaskFlowNav from '@/components/TaskFlowNav.vue'
import { useActionNotice } from '@/composables/useActionNotice'
import { isTaskActive } from '@/utils/taskStatus'

const reviewRows = ref([])
const selectedTask = ref(null)
const detail = ref(null)
const scoreRows = ref([])
const overallComment = ref('')
const reviewStatusFilter = ref('未复核')
const loadingReviewRows = ref(false)
const loadingDetail = ref(false)
const initializing = ref(false)
const savingDraft = ref(false)
const savingFinal = ref(false)
const savingItem = ref(false)
const resetting = ref(false)
const confirmingChange = ref(false)
const refreshRequired = ref(false)
const savedSnapshot = ref('')
const activeScoreTab = ref('0')
const route = useRoute()
const tabNames = ['select', 'progress', 'submissions', 'review']
const activeTab = ref(tabNames.includes(route.query.tab) ? route.query.tab : 'select')
const { actionNotice, showNotice, clearNotice } = useActionNotice()
let contextVersion = 0
let rowsSequence = 0
let summarySequence = 0
let detailSequence = 0
let navigationSequence = 0
let disposed = false

watch(() => route.query.tab, (tab) => {
  if (tabNames.includes(tab)) activeTab.value = tab
})

const reviewSummary = reactive({ total: 0, ai_done: 0, ai_failed: 0, pending: 0, reviewed: 0, average: null })
const isMutating = computed(() => initializing.value || savingDraft.value || savingFinal.value || savingItem.value || resetting.value)
const controlsDisabled = computed(() => isMutating.value || loadingDetail.value || confirmingChange.value)
const teacherTotal = computed(() => scoreRows.value.reduce((sum, row) => sum + Number(row.teacher_score || 0), 0))
const aiTotal = computed(() => scoreRows.value.reduce((sum, row) => sum + Number(row.ai_score || 0), 0))
const totalMaxScore = computed(() => scoreRows.value.reduce((sum, row) => sum + Number(row.max_score || 0), 0))
const activeScoreRow = computed(() => scoreRows.value[Number(activeScoreTab.value)] || null)
const invalidScoreRows = computed(() => scoreRows.value.filter((row) =>
  row.teacher_score === null || row.teacher_score === undefined || row.teacher_score === '' ||
  !Number.isFinite(Number(row.teacher_score)) || Number(row.teacher_score) < 0 ||
  Number(row.teacher_score) > Number(row.max_score)
).map((row) => row.item_name))
const canSave = computed(() => Boolean(detail.value) && scoreRows.value.length > 0 && !invalidScoreRows.value.length && !controlsDisabled.value && !refreshRequired.value)
const reviewImageUrls = computed(() => (detail.value?.image_paths || []).map((_, index) => api.reviewImageUrl(detail.value.submission.id, index + 1)))
const hasPendingEdits = computed(() => Boolean(detail.value) && editSnapshot() !== savedSnapshot.value)

function editSnapshot() {
  return JSON.stringify({
    scores: scoreRows.value.map((row) => [row.rubric_item_id, row.teacher_score, row.teacher_comment || '']),
    comment: overallComment.value
  })
}

async function confirmDiscardChanges() {
  if (isMutating.value || confirmingChange.value) return false
  if (!hasPendingEdits.value) return true
  confirmingChange.value = true
  try {
    await ElMessageBox.confirm('当前报告有未保存的修改。确认放弃这些修改并继续？', '未保存的修改', {
      type: 'warning', confirmButtonText: '放弃修改并继续', cancelButtonText: '继续复核', distinguishCancelAndClose: true
    })
    return !disposed
  } catch {
    return false
  } finally {
    confirmingChange.value = false
  }
}

async function beforeTaskChange() {
  if (!await confirmDiscardChanges()) return false
  // A shared picker commits only after this guard, so cancel leaves its filters intact.
  if (hasPendingEdits.value) buildScoreRows(true)
  return true
}

function invalidateContext() {
  contextVersion++
  rowsSequence++
  summarySequence++
  detailSequence++
  loadingReviewRows.value = false
  loadingDetail.value = false
}

function clearDetail() {
  detailSequence++
  loadingDetail.value = false
  detail.value = null
  scoreRows.value = []
  overallComment.value = ''
  savedSnapshot.value = ''
  refreshRequired.value = false
  activeScoreTab.value = '0'
}

async function selectTask(row) {
  if (row && isTaskActive(row) && String(selectedTask.value?.id) === String(row.id)) return
  const navigation = ++navigationSequence
  if (!await confirmDiscardChanges() || navigation !== navigationSequence || disposed) return
  invalidateContext()
  selectedTask.value = row && isTaskActive(row) ? row : null
  clearDetail()
  reviewRows.value = []
  resetSummary()
  clearNotice()
  if (!selectedTask.value) return
  const context = contextVersion
  const detailRequest = detailSequence
  const [, loaded] = await Promise.all([loadReviewSummary(), loadReviewSubmissions()])
  if (loaded && context === contextVersion && detailRequest === detailSequence) await autoSelectFirstRow()
}

async function loadAndSelectFirst(filter = reviewStatusFilter.value) {
  const navigation = ++navigationSequence
  if (!await confirmDiscardChanges() || navigation !== navigationSequence || !selectedTask.value || disposed) return
  reviewStatusFilter.value = filter
  clearDetail()
  reviewRows.value = []
  const context = contextVersion
  const detailRequest = detailSequence
  const [, loaded] = await Promise.all([loadReviewSummary(), loadReviewSubmissions()])
  if (loaded && context === contextVersion && detailRequest === detailSequence) await autoSelectFirstRow()
}

async function loadReviewSubmissions() {
  if (!selectedTask.value) return false
  const sequence = ++rowsSequence
  const context = contextVersion
  const taskId = selectedTask.value.id
  const filter = reviewStatusFilter.value
  loadingReviewRows.value = true
  try {
    const result = await api.listReviewSubmissions(taskId, filter)
    if (disposed || context !== contextVersion || sequence !== rowsSequence) return false
    if (result.ok === false) return false
    reviewRows.value = result.data || []
    return true
  } catch {
    return false
  } finally {
    if (!disposed && context === contextVersion && sequence === rowsSequence) loadingReviewRows.value = false
  }
}

async function loadReviewSummary() {
  if (!selectedTask.value) return false
  const sequence = ++summarySequence
  const context = contextVersion
  try {
    const result = await api.getReviewSummary(selectedTask.value.id)
    if (disposed || context !== contextVersion || sequence !== summarySequence) return false
    if (result.ok === false) return false
    resetSummary()
    Object.assign(reviewSummary, result.data || {})
    return true
  } catch {
    return false
  }
}

async function selectSubmission(row) {
  if (!row || isMutating.value || confirmingChange.value) return
  if (row.id === detail.value?.submission.id && !refreshRequired.value && !loadingDetail.value) {
    activeTab.value = 'review'
    return
  }
  const navigation = ++navigationSequence
  if (!await confirmDiscardChanges() || navigation !== navigationSequence || disposed) return
  if (await loadDetail(row.id)) activeTab.value = 'review'
}

async function loadDetail(submissionId, preserveTab = false) {
  const sequence = ++detailSequence
  const context = contextVersion
  loadingDetail.value = true
  try {
    const result = await api.getReviewDetail(submissionId)
    if (disposed || context !== contextVersion || sequence !== detailSequence) return false
    if (result.ok === false || !result.data?.submission) return false
    detail.value = result.data
    buildScoreRows(preserveTab)
    refreshRequired.value = false
    clearNotice()
    return true
  } catch {
    return false
  } finally {
    if (!disposed && context === contextVersion && sequence === detailSequence) loadingDetail.value = false
  }
}

function buildScoreRows(preserveTab = false) {
  if (!detail.value) return
  const activeIndex = preserveTab ? Number(activeScoreTab.value) : 0
  const byRubric = new Map((detail.value.teacher_items || []).map((item) => [Number(item.rubric_item_id), item]))
  scoreRows.value = (detail.value.ai_scores || []).map((ai) => {
    const saved = byRubric.get(Number(ai.rubric_item_id))
    const aiScore = Number(ai.ai_score || 0)
    return {
      rubric_item_id: ai.rubric_item_id,
      item_name: ai.item_name,
      max_score: Number(ai.max_score || 0),
      ai_score: aiScore,
      teacher_score: saved ? Number(saved.teacher_score || 0) : aiScore,
      teacher_comment: saved?.teacher_comment || '',
      deduction_reason: ai.deduction_reason || '',
      confidence: ai.confidence || '',
      need_teacher_review: Boolean(ai.need_teacher_review)
    }
  })
  activeScoreTab.value = String(Math.max(0, Math.min(activeIndex, scoreRows.value.length - 1)))
  overallComment.value = detail.value.teacher_score?.feedback ?? detail.value.submission.teacher_overall_comment ?? ''
  savedSnapshot.value = editSnapshot()
}

async function refreshCurrentDetail() {
  if (controlsDisabled.value || !detail.value || !await confirmDiscardChanges()) return
  await loadDetail(detail.value.submission.id, true)
}

function shortLabel(text) {
  const value = String(text || '评分项')
  return value.length > 10 ? `${value.slice(0, 10)}…` : value
}

function formatPlainScore(value) {
  const num = Number(value)
  if (!Number.isFinite(num)) return '0'
  return Number.isInteger(num) ? String(num) : num.toFixed(2)
}

function nextScoreItem() {
  if (controlsDisabled.value) return
  const index = Number(activeScoreTab.value)
  if (index < scoreRows.value.length - 1) activeScoreTab.value = String(index + 1)
}

async function confirmCurrentItem() {
  if (!canSave.value || !activeScoreRow.value) return
  const nextIndex = Math.min(Number(activeScoreTab.value) + 1, scoreRows.value.length - 1)
  savingItem.value = true
  try {
    const result = await saveReview(false)
    if (result?.ok && result.detailReloaded) {
      activeScoreTab.value = String(nextIndex)
      showNotice('success', '本项及当前修改已暂存，可继续复核。')
    }
  } finally {
    savingItem.value = false
  }
}

async function initFromAI(force) {
  if (!detail.value || controlsDisabled.value || refreshRequired.value) return
  initializing.value = true
  try {
    if (force || hasPendingEdits.value) {
      await ElMessageBox.confirm('确认使用 AI 建议分重新载入教师复核分？当前未保存修改将被放弃。', '初始化确认', { type: 'warning' })
    }
    const result = await api.initializeReviewFromAI(detail.value.submission.id, force, detail.value.submission.row_revision ?? null)
    if (result.ok) {
      await reloadAfterWrite()
      showNotice(refreshRequired.value ? 'warning' : 'success', refreshRequired.value ? '已初始化，请刷新当前报告后继续。' : (result.message || '已初始化教师确认分。'))
    } else if (isStaleError(result)) markStale()
    else showNotice('warning', result.message || '初始化失败。')
  } catch (error) {
    if (isStaleError(error)) markStale()
    // Dialog cancellation is expected; request failures are presented by the client.
  } finally {
    initializing.value = false
  }
}

async function saveDraft() {
  if (!canSave.value) return
  savingDraft.value = true
  try { await saveReview(false) } finally { savingDraft.value = false }
}

async function confirmFinal() {
  if (!canSave.value) return
  const completedId = detail.value.submission.id
  savingFinal.value = true
  try {
    const result = await saveReview(true)
    if (!result?.ok) return
    reviewStatusFilter.value = '未复核'
    const loaded = await loadReviewSubmissions()
    if (!loaded) {
      showNotice('warning', '最终成绩已保存，未复核列表刷新失败，请稍后刷新列表。')
      return
    }
    const next = reviewRows.value.find((row) => row.id !== completedId && row.review_status !== '已复核')
    if (next) {
      if (await loadDetail(next.id)) activeTab.value = 'review'
      else showNotice('warning', '最终成绩已保存，下一份报告加载失败，请从提交列表重试。')
    } else {
      clearDetail()
      activeTab.value = 'submissions'
      showNotice('success', '当前批改任务下未复核报告已处理完。')
    }
  } finally {
    savingFinal.value = false
  }
}

function isStaleError(error) {
  const code = error?.code || error?.response?.data?.code || error?.response?.data?.detail?.code
  return error?.response?.status === 409 || error?.status === 409 || /stale|revision_conflict/i.test(String(code || ''))
}

function markStale() {
  refreshRequired.value = true
  showNotice('warning', '报告已被其他操作更新，本次修改未保存。已保留当前修改，请核对后刷新报告版本；不会自动覆盖较新成绩。')
}

async function reloadAfterWrite() {
  const id = detail.value.submission.id
  refreshRequired.value = true
  savedSnapshot.value = editSnapshot()
  const [detailReloaded] = await Promise.all([loadDetail(id, true), loadReviewSummary(), loadReviewSubmissions()])
  return detailReloaded
}

async function saveReview(markCompleted) {
  if (!detail.value || !scoreRows.value.length || invalidScoreRows.value.length || refreshRequired.value) return null
  const id = detail.value.submission.id
  try {
    const result = await api.saveReviewScores(id, {
      score_rows: scoreRows.value.map((row) => ({ ...row, teacher_score: Number(row.teacher_score) })),
      overall_comment: overallComment.value,
      reviewer_name: '',
      mark_completed: markCompleted,
      expected_revision: detail.value.submission.row_revision ?? null,
      expected_ai_fingerprint: detail.value.submission.ai_fingerprint
    })
    if (!result.ok) {
      if (isStaleError(result)) markStale()
      else showNotice('error', result.message || '保存失败，当前修改仍保留。')
      return result
    }
    const detailReloaded = await reloadAfterWrite()
    showNotice(detailReloaded ? 'success' : 'warning', detailReloaded
      ? (markCompleted ? `最终成绩已确认：${formatScore(result.total_score)} 分。` : `复核分已暂存：${formatScore(result.total_score)} 分。`)
      : '成绩已保存，但最新报告版本加载失败。请刷新当前报告后继续。')
    return { ...result, detailReloaded }
  } catch (error) {
    if (isStaleError(error)) markStale()
    return null
  }
}

async function resetCurrentReview() {
  if (!detail.value || controlsDisabled.value || refreshRequired.value) return
  resetting.value = true
  try {
    await ElMessageBox.confirm('确认重置该报告的教师复核状态？已保存的教师确认分及未保存修改会被清除。', '重置确认', { type: 'warning' })
    const result = await api.resetReview(detail.value.submission.id, detail.value.submission.row_revision ?? null)
    if (result.ok) {
      await reloadAfterWrite()
      showNotice(refreshRequired.value ? 'warning' : 'success', refreshRequired.value ? '已重置，请刷新当前报告后继续。' : (result.message || '复核状态已重置。'))
    } else if (isStaleError(result)) markStale()
    else showNotice('warning', result.message || '重置失败。')
  } catch (error) {
    if (isStaleError(error)) markStale()
    // Cancellation and API errors must not discard the editor's current values.
  } finally {
    resetting.value = false
  }
}

async function autoSelectFirstRow() {
  if (!reviewRows.value.length) { clearDetail(); return }
  await loadDetail(reviewRows.value[0].id)
}

function previewText(text) {
  if (!text) return '暂无内容。'
  return text.length > 2500 ? `${text.slice(0, 2500)}\n\n……（仅显示前 2500 字）` : text
}

function downloadOriginalReport() {
  if (detail.value?.submission?.id) window.open(api.reviewOriginalDownloadUrl(detail.value.submission.id), '_blank', 'noopener,noreferrer')
}

function formatScore(value) {
  if (value === null || value === undefined || value === '') return '暂无'
  const num = Number(value)
  return Number.isFinite(num) ? num.toFixed(2) : '暂无'
}

function aiTagType(status) {
  if (status === '初评完成') return 'success'
  if (status === '初评失败') return 'danger'
  if (status === '初评中') return 'warning'
  return 'info'
}

function resetSummary() {
  Object.assign(reviewSummary, { total: 0, ai_done: 0, ai_failed: 0, pending: 0, reviewed: 0, average: null })
}

function beforeUnload(event) {
  if (!hasPendingEdits.value && !isMutating.value) return
  event.preventDefault()
  event.returnValue = ''
}

onBeforeRouteLeave(confirmDiscardChanges)
onBeforeRouteUpdate(async () => {
  if (!await beforeTaskChange()) return false
  invalidateContext()
  return true
})
onMounted(() => window.addEventListener('beforeunload', beforeUnload))
onUnmounted(() => {
  disposed = true
  navigationSequence++
  invalidateContext()
  window.removeEventListener('beforeunload', beforeUnload)
})

</script>

<style scoped>
.stack { display: grid; gap: 16px; min-width: 0; }
.mb { margin-bottom: 16px; }
.mt { margin-top: 16px; }
.function-tabs :deep(.el-tabs__content) { padding-top: 4px; }
.filter-row, .button-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.button-row { margin-top: 16px; }
.button-row.no-margin { margin-top: 0; }
.review-primary-button { font-weight: 600; }
.review-outline-button { color: var(--primary-dark); border-color: #99b5c8; }
.review-outline-button:not(.is-disabled):hover { background: var(--app-bg-soft); border-color: var(--primary); }
.review-outline-button.is-disabled { color: #68737e; border-color: var(--border); background: #f3f5f7; }
.summary-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 16px; }
.review-metric { padding: 8px 16px; border-left: 2px solid var(--border); }
.review-metric span { display: block; color: var(--text-muted); font-size: 13px; }
.review-metric strong { display: block; margin-top: 8px; color: var(--text-main); font-size: 26px; font-weight: 600; line-height: 1.2; overflow-wrap: anywhere; }
.review-metric.success strong { color: var(--el-color-success); }
.review-metric.warning strong { color: var(--warning); }
.material-panel, .score-panel { min-width: 0; background: #fff; }
.material-panel + .score-panel { margin-top: 24px; padding-top: 20px; border-top: 1px solid var(--border); }
.section-head, .detail-title-row, .score-detail-header, .quick-review-title { display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 12px; margin-bottom: 14px; }
.section-head > div, .detail-title-row > div, .score-detail-header > div { min-width: 0; }
.panel-title { color: var(--text-main); font-size: 16px; font-weight: 600; margin-bottom: 6px; }
.material-tabs :deep(.el-tabs__content) { padding-top: 8px; }
.review-image-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(180px, 100%), 1fr)); gap: 12px; }
.review-image-card { border: 1px solid var(--border); border-radius: 8px; background: #fff; padding: 10px; }
.review-image-card .el-image { width: 100%; height: 150px; border-radius: 4px; background: #f6f8fa; }
.word-preview-frame { display: block; width: 100%; height: min(820px, 72vh); min-height: 320px; border: 1px solid var(--border); border-radius: 6px; background: #f3f5f7; }
.image-caption { margin-top: 8px; color: var(--text-muted); font-weight: 500; text-align: center; }
.quick-review-block { margin-top: 16px; }
.quick-review-title { padding-top: 16px; border-top: 1px solid var(--border); }
.quick-review-title span { color: var(--text-main); font-size: 16px; font-weight: 600; }
.quick-review-title strong, .current-report-chip { color: var(--text-muted); font-size: 13px; font-weight: 500; overflow-wrap: anywhere; }
.score-total-row { display: flex; flex-wrap: wrap; gap: 8px 20px; align-items: center; padding: 12px; border-bottom: 1px solid var(--border); background: #f3f6f8; color: var(--text-main); font-size: 13px; }
.score-total-row strong { color: var(--primary-dark); font-size: 14px; font-weight: 600; }
.score-detail-block { margin-top: 24px; padding-top: 20px; border-top: 1px solid var(--border); }
.score-item-tabs :deep(.el-tabs__header) { margin-bottom: 12px; }
.score-detail-card { padding-top: 8px; background: #fff; }
.score-detail-header { padding-bottom: 12px; border-bottom: 1px solid var(--border); }
.score-detail-header strong { display: block; color: var(--text-main); font-size: 16px; font-weight: 600; margin-bottom: 6px; overflow-wrap: anywhere; }
.tag-row { display: flex; gap: 8px; flex-wrap: wrap; }
.score-detail-main { align-items: stretch; row-gap: 16px; }
.ai-reason-card { min-height: 150px; border-left: 2px solid #b7d7e9; background: #f5f9fc; padding: 14px; }
.small-title { color: var(--text-muted); font-size: 13px; font-weight: 600; margin-bottom: 10px; }
.ai-reason-card p { margin: 0; color: var(--text-main); line-height: 1.75; white-space: pre-wrap; overflow-wrap: anywhere; }
.max-score-line { color: var(--text-main); font-weight: 600; font-size: 15px; margin-bottom: 12px; }
.next-item-btn { width: 100%; margin-top: 16px; }
.text-preview { white-space: pre-wrap; overflow-wrap: anywhere; font-family: inherit; line-height: 1.7; background: #f6f8fa; border: 1px solid var(--border); border-radius: 6px; padding: 14px; max-height: 480px; overflow: auto; }
@media (max-width: 1180px) { .summary-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 600px) {
  .section-head, .detail-title-row, .quick-review-title { flex-direction: column; }
  .button-row .el-button { max-width: 100%; height: auto; min-height: 34px; padding: 8px 12px; white-space: normal; }
  .button-row .el-button :deep(span) { white-space: normal; overflow-wrap: anywhere; }
  .word-preview-frame { min-height: 280px; }
  .summary-grid { gap: 12px; }
}
</style>
