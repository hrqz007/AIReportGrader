<template>
  <el-card class="page-card">
    <template #header>
      <div class="toolbar">
        <div>
          <strong>{{ title }}</strong>
          <div class="muted">{{ description }}</div>
        </div>
        <el-button :icon="Refresh" :loading="loadingTasks || loadingBase" :disabled="controlsDisabled" @click="reload">刷新</el-button>
      </div>
    </template>

    <el-row :gutter="16" class="mb">
      <el-col :xs="24" :sm="12" :lg="6">
        <el-select :model-value="semesterFilter" :disabled="controlsDisabled" clearable aria-label="按学期筛选" placeholder="按学期筛选" style="width: 100%" @update:model-value="onSemesterChange">
          <el-option v-for="semester in semesterOptions" :key="semester" :label="semester" :value="semester" />
        </el-select>
      </el-col>
      <el-col :xs="24" :sm="12" :lg="6">
        <SearchTablePicker
          :model-value="filters.course_id"
          :disabled="controlsDisabled"
          clearable
          :items="filteredCourses"
          label-key="display_name"
          placeholder="按课程筛选"
          dialog-title="选择课程"
          :columns="courseColumns"
          @change="onCourseFilterChange"
        />
      </el-col>
      <el-col :xs="24" :sm="12" :lg="6">
        <SearchTablePicker
          :model-value="filters.class_id"
          :disabled="controlsDisabled || loadingOptions"
          clearable
          :items="classes"
          label-key="class_name"
          placeholder="按教学班筛选"
          dialog-title="选择教学班"
          :columns="classColumns"
          @change="onTaskFilterChange('class_id', $event)"
        />
      </el-col>
      <el-col :xs="24" :sm="12" :lg="6">
        <SearchTablePicker
          :model-value="filters.experiment_id"
          :disabled="controlsDisabled || loadingOptions"
          clearable
          :items="experiments"
          label-key="experiment_name"
          placeholder="按实验任务筛选"
          dialog-title="选择实验任务"
          :columns="experimentColumns"
          @change="onTaskFilterChange('experiment_id', $event)"
        />
      </el-col>
    </el-row>

    <div class="list-tools">
      <el-input :model-value="taskKeyword" :disabled="controlsDisabled" :prefix-icon="Search" clearable aria-label="搜索批改任务" placeholder="搜索批改任务、课程、教学班或实验任务" @update:model-value="onKeywordChange" />
      <span class="muted">共 {{ filteredTasks.length }} 个批改任务</span>
      <el-tag v-if="hideEnded" type="success" effect="light">仅显示进行中任务</el-tag>
    </div>

    <el-table
      v-loading="loadingTasks"
      :data="pagedTasks"
      row-key="id"
      :row-class-name="({ row }) => String(row.id) === String(selectedTaskId) ? 'is-selected-row' : ''"
      border
      stripe
      :empty-text="emptyText"
      @row-click="selectTask"
    >
      <el-table-column prop="task_name" label="批改任务" min-width="260" show-overflow-tooltip />
      <el-table-column label="课程与学期" width="190" show-overflow-tooltip>
        <template #default="{ row }">
          {{ taskCourseDisplay(row) }}
        </template>
      </el-table-column>
      <el-table-column prop="class_name" label="教学班" width="130" show-overflow-tooltip />
      <el-table-column prop="experiment_name" label="实验任务" min-width="220" show-overflow-tooltip />
      <el-table-column label="状态" width="100">
        <template #default="{ row }">
          <el-tag :type="taskStatusTagType(row.status)" effect="light">{{ normalizeTaskStatus(row.status) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="created_at" label="创建时间" width="170" />
      <el-table-column label="操作" width="76" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" :disabled="controlsDisabled || loadingTasks" :aria-label="`选择 ${row.task_name}`" @click.stop="selectTask(row)">选择</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-model:current-page="currentPage" class="task-pagination" :page-size="pageSize" :total="filteredTasks.length" :pager-count="5" layout="prev, pager, next" small />
  </el-card>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { Refresh, Search } from '@element-plus/icons-vue'
import { api } from '@/api/client'
import SearchTablePicker from '@/components/SearchTablePicker.vue'
import { mergeSemesterOptions } from '@/utils/semester'
import { isTaskActive, normalizeTaskStatus, taskStatusTagType, TASK_STATUS } from '@/utils/taskStatus'

const props = defineProps({
  title: { type: String, default: '选择批改任务' },
  description: { type: String, default: '先按学期、课程、教学班和实验任务缩小范围，再选择批改任务。' },
  emptyText: { type: String, default: '暂无批改任务' },
  hideEnded: { type: Boolean, default: true },
  autoSelectFirst: { type: Boolean, default: false },
  initialTaskId: { type: [Number, String], default: null },
  disabled: { type: Boolean, default: false },
  beforeChange: { type: Function, default: null }
})
const emit = defineEmits(['change'])
const courses = ref([])
const classes = ref([])
const experiments = ref([])
const tasks = ref([])
const loadingTasks = ref(false)
const loadingBase = ref(false)
const loadingOptions = ref(false)
const confirmingSelection = ref(false)
const taskKeyword = ref('')
const semesterFilter = ref('')
const selectedTaskId = ref(null)
const preferredTaskId = ref(null)
const currentPage = ref(1)
const pageSize = 15
let requestSequence = 0
let changeSequence = 0
let disposed = false
const filters = reactive({ course_id: null, class_id: null, experiment_id: null })
const controlsDisabled = computed(() => props.disabled || loadingBase.value)
const courseColumns = [{ prop: 'display_name', label: '课程与学期', minWidth: 260 }]
const classColumns = [{ prop: 'class_name', label: '教学班', minWidth: 220 }, { prop: 'description', label: '说明', minWidth: 220 }]
const experimentColumns = [{ prop: 'experiment_name', label: '实验任务', minWidth: 260 }, { prop: 'created_at', label: '创建时间', width: 170 }]
const semesterOptions = computed(() => mergeSemesterOptions(courses.value.map((course) => course.semester), []))
const courseOptions = computed(() => courses.value.map((course) => ({
  ...course,
  display_name: `${course.course_name || course.name || '未命名课程'} / ${course.semester || '未填写学期'}`
})))
const filteredCourses = computed(() => semesterFilter.value
  ? courseOptions.value.filter((course) => String(course.semester || '') === semesterFilter.value)
  : courseOptions.value)
const visibleTasks = computed(() => props.hideEnded ? tasks.value.filter(isTaskActive) : tasks.value)
const filteredTasks = computed(() => {
  const rows = semesterFilter.value
    ? visibleTasks.value.filter((task) => String(task.course_semester || '') === semesterFilter.value)
    : visibleTasks.value
  const text = taskKeyword.value.trim().toLowerCase()
  return text ? rows.filter((task) => [
    task.task_name, task.course_name, task.course_semester, task.class_name, task.experiment_name, task.status
  ].some((value) => String(value || '').toLowerCase().includes(text))) : rows
})
const pagedTasks = computed(() => filteredTasks.value.slice((currentPage.value - 1) * pageSize, currentPage.value * pageSize))
const isCurrent = (sequence) => !disposed && sequence === requestSequence

async function requestChange(action) {
  if (props.disabled || confirmingSelection.value || disposed) return false
  const sequence = ++changeSequence
  confirmingSelection.value = true
  let allowed = false
  try {
    allowed = !props.beforeChange || await props.beforeChange()
  } catch {
    return false
  } finally {
    if (sequence === changeSequence) confirmingSelection.value = false
  }
  if (!allowed || disposed || sequence !== changeSequence || props.disabled) return false
  await action()
  return true
}

async function reload() {
  await requestChange(() => loadBase(false))
}

async function loadBase(usePreferred = true) {
  const sequence = ++requestSequence
  loadingBase.value = true
  loadingTasks.value = true
  try {
    const result = await api.listCourses()
    if (!isCurrent(sequence)) return
    courses.value = result.data || []
    const task = usePreferred ? await loadPreferredTask() : null
    if (!isCurrent(sequence)) return
    preferredTaskId.value = task?.id || null
    if (task) {
      const course = courses.value.find((item) => String(item.id) === String(task.course_id))
      semesterFilter.value = String(course?.semester || '')
      filters.course_id = task.course_id || null
      filters.class_id = task.class_id || null
      filters.experiment_id = task.experiment_id || null
      taskKeyword.value = ''
    } else {
      if (!semesterFilter.value && semesterOptions.value.length && usePreferred) semesterFilter.value = semesterOptions.value[0]
      if (!filteredCourses.value.some((course) => String(course.id) === String(filters.course_id))) {
        filters.course_id = null
        filters.class_id = null
        filters.experiment_id = null
      }
    }
    if (!await loadOptions(sequence)) return
    await loadTasks(sequence)
  } catch {
    // The shared client presents request errors. Keep existing rows on a failed refresh.
  } finally {
    if (isCurrent(sequence)) {
      loadingBase.value = false
      loadingTasks.value = false
    }
  }
}

async function loadPreferredTask() {
  const taskId = Number(props.initialTaskId || 0)
  if (!taskId) return null
  const result = await api.getGradingTask(taskId)
  const task = result.data
  return task && (!props.hideEnded || isTaskActive(task)) ? task : null
}

async function loadOptions(sequence) {
  loadingOptions.value = true
  classes.value = []
  experiments.value = []
  try {
    const [classResult, experimentResult] = await Promise.all([
      api.listClasses(filters.course_id || undefined),
      api.listExperiments(filters.course_id || undefined)
    ])
    if (!isCurrent(sequence)) return false
    classes.value = classResult.data || []
    experiments.value = experimentResult.data || []
    if (!classes.value.some((row) => String(row.id) === String(filters.class_id))) filters.class_id = null
    if (!experiments.value.some((row) => String(row.id) === String(filters.experiment_id))) filters.experiment_id = null
    return true
  } finally {
    if (isCurrent(sequence)) loadingOptions.value = false
  }
}

async function refreshCourseFilters() {
  const sequence = ++requestSequence
  filters.class_id = null
  filters.experiment_id = null
  preferredTaskId.value = null
  tasks.value = []
  currentPage.value = 1
  emitSelection(null)
  loadingTasks.value = true
  try {
    if (await loadOptions(sequence)) await loadTasks(sequence)
  } catch {
    // Errors are reported by the shared API client.
  } finally {
    if (isCurrent(sequence)) loadingTasks.value = false
  }
}

async function onSemesterChange(value) {
  await requestChange(async () => {
    semesterFilter.value = value || ''
    if (!filteredCourses.value.some((course) => String(course.id) === String(filters.course_id))) filters.course_id = null
    await refreshCourseFilters()
  })
}

async function onCourseFilterChange(value) {
  await requestChange(async () => {
    filters.course_id = value
    await refreshCourseFilters()
  })
}

async function onTaskFilterChange(key, value) {
  await requestChange(async () => {
    filters[key] = value
    preferredTaskId.value = null
    tasks.value = []
    currentPage.value = 1
    emitSelection(null)
    await loadTasks()
  })
}

async function onKeywordChange(value) {
  await requestChange(() => {
    taskKeyword.value = value
    currentPage.value = 1
    if (!filteredTasks.value.some((row) => String(row.id) === String(selectedTaskId.value))) emitSelection(null)
  })
}

async function loadTasks(sequence = ++requestSequence) {
  loadingTasks.value = true
  try {
    const result = await api.listGradingTasks({
      course_id: filters.course_id || undefined,
      class_id: filters.class_id || undefined,
      experiment_id: filters.experiment_id || undefined,
      include_ended: !props.hideEnded,
      status: props.hideEnded ? TASK_STATUS.active : undefined
    })
    if (!isCurrent(sequence)) return
    tasks.value = result.data || []
    currentPage.value = Math.min(currentPage.value, Math.max(1, Math.ceil(filteredTasks.value.length / pageSize)))
    const current = filteredTasks.value.find((task) => String(task.id) === String(selectedTaskId.value))
    const preferred = filteredTasks.value.find((task) => String(task.id) === String(preferredTaskId.value))
    preferredTaskId.value = null
    const next = preferred || current || (props.autoSelectFirst ? filteredTasks.value[0] : null)
    if (String(next?.id ?? null) !== String(selectedTaskId.value)) {
      // Recheck after I/O: the user may have edited the active report while refreshing.
      await requestChange(() => { if (isCurrent(sequence)) emitSelection(next) })
    }
  } catch {
    // Leave errors to the shared client; stale requests never replace current state.
  } finally {
    if (isCurrent(sequence)) loadingTasks.value = false
  }
}

async function selectTask(row) {
  if (!row || loadingTasks.value || loadingOptions.value || (props.hideEnded && !isTaskActive(row))) return
  if (String(selectedTaskId.value) === String(row.id)) return
  await requestChange(() => emitSelection(row))
}

function taskCourseDisplay(row) {
  return courseOptions.value.find((item) => String(item.id) === String(row.course_id))?.display_name || row.course_name || '未命名课程'
}

function emitSelection(row) {
  const id = row?.id ?? null
  if (String(selectedTaskId.value) === String(id)) return
  selectedTaskId.value = id
  emit('change', row || null)
}

onMounted(() => loadBase())
onUnmounted(() => { disposed = true; requestSequence++; changeSequence++ })
watch(() => props.initialTaskId, (value, oldValue) => {
  if (String(value || '') !== String(oldValue || '')) requestChange(() => loadBase(true))
})
watch(() => props.hideEnded, () => requestChange(() => loadTasks()))
</script>

<style scoped>
.mb {
  margin-bottom: 16px;
  row-gap: 12px;
}

.list-tools {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.list-tools .el-input {
  max-width: 460px;
}
.task-pagination { margin-top: 14px; justify-content: flex-end; }
</style>
