<template>
  <div class="search-table-picker">
    <button
      type="button"
      class="picker-trigger"
      :class="{ disabled }"
      :disabled="disabled"
      :aria-label="`${dialogTitle}：${selectedLabel || placeholder}`"
      aria-haspopup="dialog"
      :aria-expanded="visible"
      @click="openDialog"
    >
      <span class="picker-label" :class="{ placeholder: !selectedLabel }">{{ selectedLabel || placeholder }}</span>
      <el-icon class="open-action"><ArrowDown /></el-icon>
    </button>
    <el-tooltip v-if="clearable && modelValue != null" content="清空选择" placement="top">
      <button type="button" class="clear-action" :disabled="disabled" aria-label="清空选择" @click="clearValue">
        <el-icon><Close /></el-icon>
      </button>
    </el-tooltip>

    <el-dialog v-model="visible" :title="dialogTitle" width="min(880px, calc(100vw - 24px))" top="5vh" append-to-body @opened="searchInput?.focus()">
      <div class="dialog-stack">
        <el-input
          ref="searchInput"
          v-model="keyword"
          clearable
          :prefix-icon="Search"
          :aria-label="searchPlaceholder"
          :placeholder="searchPlaceholder"
          @keyup.enter="selectUnique"
        />
        <el-table
          :data="pagedItems"
          :row-key="valueKey"
          :row-class-name="({ row }) => row[valueKey] === modelValue ? 'is-selected-row' : ''"
          border
          stripe
          highlight-current-row
          height="min(420px, 48vh)"
          :empty-text="emptyText"
          @row-click="choose"
        >
          <el-table-column
            v-for="column in normalizedColumns"
            :key="column.prop"
            :prop="column.prop"
            :label="column.label"
            :width="column.width"
            :min-width="column.minWidth"
            :show-overflow-tooltip="column.tooltip !== false"
          />
          <el-table-column width="76" label="操作" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" :disabled="disabled" :aria-label="`选择 ${row[labelKey] || ''}`" @click.stop="choose(row)">选择</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div class="picker-pagination">
          <span class="muted" role="status">共 {{ filteredItems.length }} 项</span>
          <el-pagination v-model:current-page="currentPage" :page-size="pageSize" :total="filteredItems.length" :pager-count="5" layout="prev, pager, next" small />
        </div>
      </div>
      <template #footer>
        <el-button @click="visible = false">取消</el-button>
        <el-button v-if="clearable" @click="clearValue">清空选择</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { ArrowDown, Close, Search } from '@element-plus/icons-vue'

const props = defineProps({
  modelValue: { type: [String, Number, null], default: null },
  items: { type: Array, default: () => [] },
  valueKey: { type: String, default: 'id' },
  labelKey: { type: String, default: 'name' },
  placeholder: { type: String, default: '请选择' },
  dialogTitle: { type: String, default: '选择项目' },
  searchPlaceholder: { type: String, default: '输入关键词搜索' },
  emptyText: { type: String, default: '暂无可选数据' },
  columns: { type: Array, default: () => [] },
  clearable: { type: Boolean, default: false },
  disabled: { type: Boolean, default: false },
  searchKeys: { type: Array, default: () => [] }
})

const emit = defineEmits(['update:modelValue', 'change'])
const visible = ref(false)
const keyword = ref('')
const searchInput = ref(null)
const currentPage = ref(1)
const pageSize = 20

const selected = computed(() => props.items.find((item) => item?.[props.valueKey] === props.modelValue))
const selectedLabel = computed(() => selected.value ? String(selected.value[props.labelKey] ?? '') : '')
const normalizedColumns = computed(() => {
  if (props.columns.length) return props.columns
  return [{ prop: props.labelKey, label: '名称', minWidth: 220 }]
})
const searchableKeys = computed(() => {
  if (props.searchKeys.length) return props.searchKeys
  return [...new Set([props.labelKey, ...normalizedColumns.value.map((item) => item.prop)])]
})
const filteredItems = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  if (!text) return props.items
  return props.items.filter((item) => searchableKeys.value.some((key) => String(item?.[key] ?? '').toLowerCase().includes(text)))
})
const pagedItems = computed(() => filteredItems.value.slice((currentPage.value - 1) * pageSize, currentPage.value * pageSize))
watch(keyword, () => { currentPage.value = 1 })
watch(() => props.items, () => { currentPage.value = 1 })
watch(() => filteredItems.value.length, (length) => {
  currentPage.value = Math.min(currentPage.value, Math.max(1, Math.ceil(length / pageSize)))
})
watch(() => props.disabled, (disabled) => { if (disabled) visible.value = false })

function openDialog() {
  if (props.disabled) return
  keyword.value = ''
  currentPage.value = 1
  visible.value = true
}

function choose(row) {
  if (props.disabled || !row) return
  const value = row?.[props.valueKey]
  emit('update:modelValue', value)
  emit('change', value, row)
  visible.value = false
}

function clearValue() {
  if (props.disabled) return
  emit('update:modelValue', null)
  emit('change', null, null)
  visible.value = false
}

function selectUnique(event) {
  if (event?.isComposing || event?.keyCode === 229) return
  if (filteredItems.value.length === 1) choose(filteredItems.value[0])
}
</script>

<style scoped>
.search-table-picker { position: relative; min-width: 0; }
.picker-trigger {
  width: 100%;
  min-height: 32px;
  padding: 5px 10px 5px 12px;
  border: 1px solid var(--el-border-color);
  border-radius: 6px;
  background: #fff;
  color: var(--text-main);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  cursor: pointer;
  text-align: left;
  transition: border-color 0.15s ease;
}

.picker-trigger:hover {
  border-color: var(--primary);
}

.picker-trigger.disabled {
  cursor: not-allowed;
  color: var(--text-muted);
  background: #f3f5f7;
}

.placeholder {
  color: var(--text-muted);
}

.picker-label { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.search-table-picker:has(.clear-action) .picker-label { padding-right: 26px; }
.open-action { flex-shrink: 0; color: var(--text-muted); }

.clear-action {
  position: absolute;
  right: 30px;
  top: 50%;
  transform: translateY(-50%);
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border: 0;
  border-radius: 4px;
  background: #fff;
  color: var(--text-muted);
  cursor: pointer;
}
.clear-action:hover { color: var(--primary); background: var(--app-bg-soft); }
.clear-action:disabled { cursor: not-allowed; background: #f3f5f7; }
.picker-pagination { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }

.dialog-stack {
  display: grid;
  gap: 12px;
}
</style>
