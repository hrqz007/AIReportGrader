import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { parse as parseJavaScript } from '@babel/parser'
import { compileScript, compileStyle, compileTemplate, parse } from '@vue/compiler-sfc'
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue'
import { isTaskActive, normalizeTaskStatus, taskStatusTagType, TASK_STATUS } from '../src/utils/taskStatus.js'
import { mergeSemesterOptions } from '../src/utils/semester.js'

const files = ['App.vue', 'views/DashboardView.vue', 'views/ReviewView.vue', 'components/SearchTablePicker.vue', 'components/GradingTaskSelectPanel.vue']
const source = (file) => readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8')
const deferred = () => {
  let resolve, reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
const flush = async () => { for (let i = 0; i < 8; i++) await nextTick() }
const ok = (data) => ({ ok: true, data })
const task = (id) => ({ id, status: TASK_STATUS.active, task_name: `Task ${id}`, course_semester: '2026', course_id: id })
const report = (id = 11, revision = 1) => ({
  submission: { id, row_revision: revision, ai_fingerprint: 'ai-v1', review_status: '未复核' },
  ai_scores: [1, 2].map((n) => ({ rubric_item_id: n, item_name: `Item ${n}`, max_score: 10, ai_score: 8 })),
  teacher_items: [], image_paths: []
})

// Execute the real setup bodies with Vue reactivity and mocked I/O, without a server or production data.
function setup(t, file, { api = {}, props = {}, confirm = async () => {}, expose = [] } = {}) {
  const descriptor = parse(source(file)).descriptor
  const body = descriptor.scriptSetup.content
  const ast = parseJavaScript(body, { sourceType: 'module' })
  let executable = body
  for (const node of ast.program.body.filter((node) => node.type === 'ImportDeclaration').reverse()) {
    executable = executable.slice(0, node.start) + executable.slice(node.end)
  }
  const names = ast.program.body.flatMap((node) => {
    if (node.type === 'FunctionDeclaration') return [node.id.name]
    if (node.type === 'VariableDeclaration') return node.declarations.flatMap(({ id }) => id.type === 'Identifier' ? [id.name] : [])
    return []
  })
  const emitted = []
  const listeners = new Map()
  const hooks = {}
  const notices = []
  const scope = effectScope()
  const dependencies = {
    computed, reactive, ref, watch, api,
    Collection: {}, Files: {}, EditPen: {}, Setting: {},
    isTaskActive, normalizeTaskStatus, taskStatusTagType, TASK_STATUS, mergeSemesterOptions,
    onMounted: (fn) => { hooks.mount = fn }, onUnmounted: (fn) => { hooks.unmount = fn },
    onBeforeRouteLeave: (fn) => { hooks.leave = fn }, onBeforeRouteUpdate: (fn) => { hooks.update = fn },
    useRoute: () => reactive({ query: {} }),
    ElMessageBox: { confirm: (...args) => confirm(...args) },
    useActionNotice: () => ({ actionNotice: ref(null), showNotice: (...args) => notices.push(args), clearNotice: () => {} }),
    defineProps: (schema) => reactive(Object.fromEntries(Object.entries(schema).map(([key, item]) => [
      key, key in props ? props[key] : (typeof item.default === 'function' && item.type !== Function ? item.default() : item.default)
    ]))),
    defineEmits: () => (...args) => emitted.push(args),
    window: { addEventListener: (key, fn) => listeners.set(key, fn), removeEventListener: (key) => listeners.delete(key), open: () => {} }
  }
  const state = scope.run(() => new Function(...Object.keys(dependencies), `${executable}\nreturn { ${[...names, ...expose].join(', ')} }`)(...Object.values(dependencies)))
  t.after(() => { hooks.unmount?.(); scope.stop() })
  return { state, emitted, hooks, listeners, notices }
}

function review(t, options = {}) {
  let current = report()
  const writes = []
  const api = {
    getReviewDetail: async (id) => ok(id === current.submission.id ? structuredClone(current) : report(id)),
    getReviewSummary: async () => ok({ total: 2, pending: 1 }),
    listReviewSubmissions: async () => ok([{ id: 11, review_status: '未复核' }]),
    saveReviewScores: async (id, payload) => {
      writes.push({ id, payload })
      current = { ...current, submission: { ...current.submission, row_revision: current.submission.row_revision + 1 }, teacher_items: payload.score_rows, teacher_score: { feedback: payload.overall_comment } }
      return { ok: true, total_score: 16 }
    },
    resetReview: async () => ({ ok: true }),
    initializeReviewFromAI: async () => ({ ok: true }),
    ...options.api
  }
  const harness = setup(t, 'views/ReviewView.vue', { ...options, api })
  harness.state.selectedTask.value = task(1)
  harness.state.detail.value = report()
  harness.state.buildScoreRows()
  return { ...harness, writes, api }
}

test('owned SFC scripts, templates and scoped styles compile without a build', () => {
  for (const file of files) {
    const { descriptor, errors } = parse(source(file), { filename: file })
    assert.deepEqual(errors, [])
    const script = compileScript(descriptor, { id: file })
    const template = compileTemplate({ source: descriptor.template.content, filename: file, id: file, compilerOptions: { bindingMetadata: script.bindings } })
    assert.deepEqual(template.errors, [], file)
    for (const style of descriptor.styles) assert.deepEqual(compileStyle({ source: style.content, id: file, scoped: style.scoped }).errors, [])
  }
  const css = source('styles/main.css')
  assert.deepEqual(compileStyle({ source: css, id: 'shared' }).errors, [])
  assert.doesNotMatch(css, /gradient\(/)
  assert.match(source('App.vue'), /src="\/favicon.png"/)
  assert.doesNotMatch(source('views/ReviewView.vue'), /isActiveTask|@current-change/)
  assert.doesNotMatch(source('views/DashboardView.vue'), /health\.database|dashboard-hero|当前建设重点|gradient\(/)
  assert.match(source('views/ReviewView.vue'), /:key="`\$\{detail.submission.id\}:\$\{activeScoreRow.rubric_item_id\}`"/)
})

test('confirm item persists a draft, reloads revision, then advances exactly one item', async (t) => {
  const { state: s, writes } = review(t)
  s.scoreRows.value[0].teacher_score = 7
  s.overallComment.value = 'Draft comment'
  await s.confirmCurrentItem()
  assert.equal(writes.length, 1)
  assert.equal(writes[0].payload.mark_completed, false)
  assert.equal(writes[0].payload.expected_revision, 1)
  assert.equal(writes[0].payload.expected_ai_fingerprint, 'ai-v1')
  assert.equal(s.detail.value.submission.row_revision, 2)
  assert.equal(s.scoreRows.value[0].teacher_score, 7)
  assert.equal(s.activeScoreTab.value, '1')
  assert.equal(s.hasPendingEdits.value, false)
  await s.saveDraft()
  assert.equal(writes[1].payload.expected_revision, 2)
  assert.equal(s.savingItem.value, false)
})

test('failed item save preserves edits and active tab', async (t) => {
  const { state: s } = review(t, { api: { saveReviewScores: async () => { throw new Error('offline') } } })
  s.scoreRows.value[0].teacher_score = 6
  await s.confirmCurrentItem()
  assert.equal(s.activeScoreTab.value, '0')
  assert.equal(s.hasPendingEdits.value, true)
  assert.equal(s.savingItem.value, false)
})

test('stale save is not retried and requires explicit refresh while retaining edits', async (t) => {
  let calls = 0
  let allow = false
  const { state: s } = review(t, {
    confirm: async () => { if (!allow) throw new Error('cancel') },
    api: { saveReviewScores: async () => { calls++; throw { response: { status: 409 } } }, getReviewDetail: async () => ok(report(11, 8)) }
  })
  s.scoreRows.value[0].teacher_score = 3
  await s.saveDraft()
  assert.equal(s.refreshRequired.value, true)
  assert.equal(s.hasPendingEdits.value, true)
  await s.saveDraft()
  assert.equal(calls, 1)
  await s.refreshCurrentDetail()
  assert.equal(s.scoreRows.value[0].teacher_score, 3)
  allow = true
  await s.refreshCurrentDetail()
  assert.equal(s.detail.value.submission.row_revision, 8)
  assert.equal(s.refreshRequired.value, false)
})

test('successful save with failed detail reload blocks another write with the old revision', async (t) => {
  const { state: s, writes } = review(t, { api: { getReviewDetail: async () => { throw new Error('offline') } } })
  s.scoreRows.value[0].teacher_score = 2
  await s.confirmCurrentItem()
  assert.equal(writes.length, 1)
  assert.equal(s.refreshRequired.value, true)
  assert.equal(s.activeScoreTab.value, '0')
  await s.confirmFinal()
  assert.equal(writes.length, 1)
})

test('writes, resets, selection, filters and routing are mutually exclusive during save', async (t) => {
  const pending = deferred()
  let saves = 0, resets = 0, initializes = 0
  const { state: s, hooks } = review(t, { api: {
    saveReviewScores: async () => { saves++; return pending.promise },
    resetReview: async () => { resets++; return { ok: true } },
    initializeReviewFromAI: async () => { initializes++; return { ok: true } }
  } })
  const first = s.confirmCurrentItem()
  assert.equal(s.savingItem.value, true)
  await s.saveDraft(); await s.confirmFinal(); await s.confirmCurrentItem()
  await s.resetCurrentReview(); await s.initFromAI(true)
  await s.selectSubmission({ id: 22 }); await s.selectTask(task(2)); await s.loadAndSelectFirst('全部')
  assert.equal(await hooks.leave(), false)
  assert.equal(saves, 1); assert.equal(resets, 0); assert.equal(initializes, 0)
  assert.equal(s.selectedTask.value.id, 1)
  assert.equal(s.reviewStatusFilter.value, '未复核')
  assert.equal(s.detail.value.submission.id, 11)
  pending.resolve({ ok: true, total_score: 16 })
  await first
})

test('final confirmation reloads and selects the next pending report', async (t) => {
  const { state: s, writes } = review(t, { api: { listReviewSubmissions: async () => ok([{ id: 11, review_status: '已复核' }, { id: 22, review_status: '未复核' }]) } })
  await s.confirmFinal()
  assert.equal(writes[0].payload.mark_completed, true)
  assert.equal(s.detail.value.submission.id, 22)
  assert.equal(s.activeTab.value, 'review')
  assert.equal(s.savingFinal.value, false)
})

test('final confirmation clears the editor only when pending list loaded empty', async (t) => {
  const { state: s } = review(t, { api: { listReviewSubmissions: async () => ok([]) } })
  await s.confirmFinal()
  assert.equal(s.detail.value, null)
  assert.equal(s.activeTab.value, 'submissions')
})

test('cancel preserves report, task, status filter, route and local edits', async (t) => {
  const { state: s, hooks } = review(t, { confirm: async () => { throw new Error('cancel') } })
  s.overallComment.value = 'unsaved'
  await s.selectSubmission({ id: 22 }); await s.selectTask(task(2)); await s.loadAndSelectFirst('全部')
  assert.equal(await hooks.leave(), false)
  assert.equal(await hooks.update(), false)
  assert.equal(await s.beforeTaskChange(), false)
  assert.equal(s.detail.value.submission.id, 11)
  assert.equal(s.selectedTask.value.id, 1)
  assert.equal(s.reviewStatusFilter.value, '未复核')
  assert.equal(s.overallComment.value, 'unsaved')
})

test('beforeunload warns only for edits or active writes, and listener is removed', (t) => {
  const { state: s, hooks, listeners } = review(t)
  hooks.mount()
  assert.ok(listeners.has('beforeunload'))
  let prevented = 0
  const event = { preventDefault: () => { prevented++ } }
  s.beforeUnload(event)
  assert.equal(prevented, 0)
  s.overallComment.value = 'unsaved'
  s.beforeUnload(event)
  assert.equal(prevented, 1)
  assert.equal(event.returnValue, '')
  hooks.unmount()
  assert.equal(listeners.has('beforeunload'), false)
})

test('latest detail response wins even when older request completes last', async (t) => {
  const old = deferred(), latest = deferred()
  const { state: s } = review(t, { api: { getReviewDetail: (id) => id === 22 ? old.promise : latest.promise } })
  const first = s.selectSubmission({ id: 22 })
  await flush()
  const second = s.selectSubmission({ id: 33 })
  await flush()
  old.resolve(ok(report(22)))
  await first
  assert.equal(s.loadingDetail.value, true)
  assert.equal(s.detail.value.submission.id, 11)
  latest.resolve(ok(report(33)))
  await second
  assert.equal(s.detail.value.submission.id, 33)
  assert.equal(s.loadingDetail.value, false)
})

test('old task list and summary cannot overwrite a newer selected task', async (t) => {
  const rows = deferred(), summary = deferred()
  const { state: s } = review(t, { api: {
    listReviewSubmissions: (id) => id === 2 ? rows.promise : Promise.resolve(ok([{ id: 33 }])),
    getReviewSummary: (id) => id === 2 ? summary.promise : Promise.resolve(ok({ total: 33 }))
  } })
  const first = s.selectTask(task(2))
  await flush()
  await s.selectTask(task(3))
  rows.resolve(ok([{ id: 22 }]))
  summary.resolve(ok({ total: 22 }))
  await first
  assert.equal(s.selectedTask.value.id, 3)
  assert.equal(s.reviewSummary.total, 33)
  assert.equal(s.detail.value.submission.id, 33)
})

test('empty, negative, nonfinite and above-max scores cannot be written', async (t) => {
  const { state: s, writes } = review(t)
  for (const value of [null, undefined, '', NaN, Infinity, -1, 11]) {
    s.scoreRows.value[0].teacher_score = value
    await s.confirmCurrentItem(); await s.saveDraft(); await s.confirmFinal()
  }
  assert.equal(writes.length, 0)
  s.scoreRows.value[0].teacher_score = 0
  assert.equal(s.canSave.value, true)
})

test('picker paginates, resets page on search, and Enter selects only a unique non-IME result', async (t) => {
  const items = Array.from({ length: 45 }, (_, i) => ({ id: i + 1, name: `Item ${i + 1}` }))
  const { state: s, emitted } = setup(t, 'components/SearchTablePicker.vue', { props: { items, clearable: true } })
  assert.equal(s.pagedItems.value.length, 20)
  s.currentPage.value = 3
  assert.equal(s.pagedItems.value.length, 5)
  s.selectUnique({})
  assert.equal(emitted.length, 0)
  s.keyword.value = 'Item 45'
  await flush()
  assert.equal(s.currentPage.value, 1)
  s.selectUnique({ isComposing: true })
  assert.equal(emitted.length, 0)
  s.selectUnique({})
  assert.equal(emitted[0][1], 45)
  s.props.disabled = true
  s.clearValue(); s.choose(items[0]); s.openDialog()
  assert.equal(emitted.length, 2)
})

test('task picker cancellation does not commit a filter or selection', async (t) => {
  const { state: s, emitted } = setup(t, 'components/GradingTaskSelectPanel.vue', { props: { beforeChange: async () => false } })
  s.tasks.value = [task(1), task(2)]
  s.selectedTaskId.value = 1
  await s.onSemesterChange('2027')
  await s.onCourseFilterChange(2)
  await s.onTaskFilterChange('class_id', 2)
  await s.onKeywordChange('Task 2')
  await s.selectTask(task(2))
  assert.equal(s.semesterFilter.value, '')
  assert.equal(s.filters.course_id, null)
  assert.equal(s.filters.class_id, null)
  assert.equal(s.taskKeyword.value, '')
  assert.equal(s.selectedTaskId.value, 1)
  assert.equal(emitted.length, 0)
})

test('task keyword filtering clears a now-hidden selected task', async (t) => {
  const { state: s, emitted } = setup(t, 'components/GradingTaskSelectPanel.vue')
  s.tasks.value = [task(1), task(2)]
  s.selectedTaskId.value = 1
  await s.onKeywordChange('Task 2')
  assert.equal(s.selectedTaskId.value, null)
  assert.deepEqual(emitted, [['change', null]])
})

test('course option and task list requests ignore superseded responses', async (t) => {
  const oldClasses = deferred(), oldExperiments = deferred()
  const { state: s } = setup(t, 'components/GradingTaskSelectPanel.vue', { api: {
    listClasses: (id) => id === 1 ? oldClasses.promise : Promise.resolve(ok([{ id: 20 }])),
    listExperiments: (id) => id === 1 ? oldExperiments.promise : Promise.resolve(ok([{ id: 200 }])),
    listGradingTasks: async (filter) => ok([task(filter.course_id)])
  } })
  const first = s.onCourseFilterChange(1)
  await flush()
  await s.onCourseFilterChange(2)
  oldClasses.resolve(ok([{ id: 10 }]))
  oldExperiments.resolve(ok([{ id: 100 }]))
  await first
  assert.equal(s.filters.course_id, 2)
  assert.equal(s.classes.value[0].id, 20)
  assert.equal(s.experiments.value[0].id, 200)
  assert.equal(s.tasks.value[0].id, 2)
  assert.equal(s.loadingTasks.value, false)
  assert.equal(s.loadingOptions.value, false)
})

test('initialize and reset send loaded revision and preserve edits on stale conflict', async (t) => {
  for (const method of ['initialize', 'reset']) {
    let args
    const action = async (...values) => { args = values; throw { response: { status: 409 } } }
    const { state: s } = review(t, { api: method === 'initialize' ? { initializeReviewFromAI: action } : { resetReview: action } })
    s.detail.value.submission.row_revision = 7
    s.scoreRows.value[0].teacher_score = 5
    if (method === 'initialize') await s.initFromAI(true)
    else await s.resetCurrentReview()
    assert.deepEqual(args, method === 'initialize' ? [11, true, 7] : [11, 7])
    assert.equal(s.refreshRequired.value, true)
    assert.equal(s.hasPendingEdits.value, true)
    assert.equal(s.scoreRows.value[0].teacher_score, 5)
    assert.equal(s.isMutating.value, false)
  }
})

test('late task refresh rechecks permission before clearing the active selection', async (t) => {
  const pending = deferred()
  const { state: s, emitted } = setup(t, 'components/GradingTaskSelectPanel.vue', {
    props: { beforeChange: async () => false }, api: { listGradingTasks: () => pending.promise }
  })
  s.selectedTaskId.value = 1
  const request = s.loadTasks()
  pending.resolve(ok([]))
  await request
  assert.equal(s.selectedTaskId.value, 1)
  assert.equal(emitted.length, 0)
})

test('dashboard newest task board wins and failed summaries stay unknown', async (t) => {
  const old = deferred()
  let calls = 0
  const { state: s } = setup(t, 'views/DashboardView.vue', { api: {
    listGradingTasks: () => ++calls === 1 ? old.promise : Promise.resolve(ok([task(2)])),
    getTaskSummary: async () => { throw new Error('unavailable') }
  } })
  const first = s.loadTaskBoard()
  await s.loadTaskBoard()
  old.resolve(ok([task(1)]))
  await first
  assert.equal(s.taskBoardRows.value[0].id, 2)
  assert.equal(s.taskBoardRows.value[0].reviewed_count, '-')
  assert.equal(s.taskBoardLoading.value, false)
})

test('dashboard does not retain database paths or invent converter availability', async (t) => {
  const { state: s } = setup(t, 'views/DashboardView.vue', { api: {
    health: async () => ({ ok: true, database: 'private/long/path', docx_preview_converter: null })
  } })
  await s.loadHealth()
  assert.equal(s.previewStatus.value, '未检测')
  assert.equal('database' in s.health, false)
})
