import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'

const source = readFileSync(new URL('../frontend/src/views/AIScoringView.vue', import.meta.url), 'utf8')
const script = source.split('<script setup>')[1].split('</script>')[0].replace(/^import .*$/gm, '')

function harness(overrides = {}) {
  const notices = []
  let cleanup
  const api = {
    listSubmissions: async () => ({ data: [] }),
    getAISummary: async () => ({ data: {} }),
    latestScoringJob: async () => ({ data: null }),
    getDefaultAIProvider: async () => ({ data: { text_model: 'test' } }),
    getScoringSettings: async () => ({ data: { prompt_version: 'test-version' } }),
    getSubmission: async id => ({ data: { id } }),
    listAIScores: async () => ({ data: [] }),
    ...overrides
  }
  const context = vm.createContext({
    ref: value => ({ value }), reactive: value => value,
    computed: getter => ({ get value() { return getter() } }),
    watch: () => {}, onMounted: () => {}, onBeforeUnmount: fn => { cleanup = fn },
    useRoute: () => ({ query: {} }),
    useActionNotice: () => ({ actionNotice: {}, clearNotice() {}, showNotice: (...args) => notices.push(args) }),
    isTaskActive: task => task?.status === '进行中',
    ElMessageBox: { confirm: async () => {} }, api, setTimeout: () => 1, clearTimeout: () => {},
  })
  vm.runInContext(`${script}\nglobalThis.view = {selectTask,selectSubmission,scoreTask,scoreOne,resetAI,pollJob,loadDefaultConfig,selectedTask,selectedDetail,defaultConfig,scoringSettings,scoringJob,batchScoring,startingJob,singleScoringId}`, context)
  return { view: context.view, notices, cleanup: () => cleanup() }
}

let starts = 0
const first = harness({ latestScoringJob: async () => ({ data: { id: 'persisted', status: 'running', total: 5, processed: 2 } }), scoreTask: async () => { starts++ } })
await first.view.selectTask({ id: 1, status: '进行中' })
assert.equal(first.view.scoringJob.value.id, 'persisted')
assert.equal(first.view.batchScoring.value, true)
await first.view.scoreTask(false)
assert.equal(starts, 0)
await first.view.loadDefaultConfig()
assert.equal(first.view.scoringSettings.value.prompt_version, 'test-version')
first.cleanup()
console.log('PASS: persisted progress recovers and prevents another batch start')

const pending = new Map()
const second = harness({ getSubmission: id => new Promise(resolve => pending.set(id, resolve)) })
const older = second.view.selectSubmission({ id: 1 })
const newer = second.view.selectSubmission({ id: 2 })
pending.get(2)({ data: { id: 2 } })
await newer
pending.get(1)({ data: { id: 1 } })
await older
assert.equal(second.view.selectedDetail.value.id, 2)
second.cleanup()
console.log('PASS: stale report response cannot replace the current selection')

const third = harness({ resetSubmissionAI: async () => ({ ok: false, message: 'Protected teacher grade' }) })
await third.view.resetAI({ id: 1 })
assert.equal(third.notices.at(-1)[0], 'warning')
assert.equal(third.notices.at(-1)[1], 'Protected teacher grade')
third.cleanup()
console.log('PASS: rejected reset never displays false success')

let resolveScore
const fourth = harness({ scoreSubmission: () => new Promise(resolve => { resolveScore = resolve }) })
fourth.view.defaultConfig.value = { text_model: 'test' }
fourth.view.selectedTask.value = { id: 1, status: '进行中' }
const score = fourth.view.scoreOne({ id: 1, match_status: '已匹配', parse_status: '解析完成' })
await fourth.view.selectTask({ id: 2, status: '进行中' })
resolveScore({ ok: true })
await score
assert.equal(fourth.view.selectedTask.value.id, 2)
assert.equal(fourth.view.selectedDetail.value, null)
fourth.cleanup()
console.log('PASS: a previous task scoring response cannot select its old report')
