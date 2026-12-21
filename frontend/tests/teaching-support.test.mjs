import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { parse as parseJavaScript } from '@babel/parser'
import { compileScript, compileStyle, compileTemplate, parse } from '@vue/compiler-sfc'
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue'

const source = file => readFileSync(new URL(`../src/components/${file}.vue`, import.meta.url), 'utf8')
const flush = async () => { for (let i = 0; i < 8; i++) await nextTick() }
function deferred() { let resolve; const promise = new Promise(r => { resolve = r }); return { promise, resolve } }
function setup(t, file, api, propValues = {}) {
  const script = parse(source(file)).descriptor.scriptSetup.content
  const ast = parseJavaScript(script, { sourceType: 'module' })
  let body = script
  for (const node of ast.program.body.filter(node => node.type === 'ImportDeclaration').reverse()) body = body.slice(0, node.start) + body.slice(node.end)
  const names = ast.program.body.flatMap(node => node.type === 'FunctionDeclaration' ? [node.id.name] : node.type === 'VariableDeclaration' ? node.declarations.filter(d => d.id.type === 'Identifier').map(d => d.id.name) : [])
  const hooks = {}, notices = [], timers = new Map()
  const scope = effectScope(), props = reactive(propValues)
  let nextTimer = 0
  const deps = { computed, effectScope, reactive, ref, watch, api, defineProps: () => props,
    onMounted: fn => { hooks.mount = fn }, onBeforeUnmount: fn => { hooks.unmount = fn },
    setTimeout: fn => { timers.set(++nextTimer, fn); return nextTimer }, clearTimeout: id => timers.delete(id),
    useActionNotice: () => ({ actionNotice: ref(null), showNotice: (...args) => notices.push(args), clearNotice: () => {} }) }
  const state = scope.run(() => new Function(...Object.keys(deps), `${body}\nreturn {${names.join(',')}}`)(...Object.values(deps)))
  t.after(() => { hooks.unmount?.(); scope.stop() })
  return { state, hooks, notices, props, timers }
}
const settings = { enabled: true, directory: '', retention: 7, include_api_keys: false, resolved_directory: 'D:/test-only', history: [], state: 'idle' }
const qualityResult = id => ({ data: { task: { id }, samples: [{ id: id * 10, eligible: true, student_name: 'Synthetic', student_no: '0001' }] } })

test('new component templates, scripts and styles compile', () => {
  for (const name of ['AutomaticBackupPanel', 'AutomaticBackupAlert', 'DiagnosticsPanel', 'ScoringQualityPanel']) {
    const { descriptor, errors } = parse(source(name))
    assert.deepEqual(errors, [])
    const script = compileScript(descriptor, { id: name })
    assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: name, id: name, compilerOptions: { bindingMetadata: script.bindings } }).errors, [])
    for (const style of descriptor.styles) assert.deepEqual(compileStyle({ source: style.content, id: name, scoped: style.scoped }).errors, [])
  }
})

test('quality task switch rejects stale response and clears selection', async t => {
  const old = deferred(), fresh = deferred()
  const h = setup(t, 'ScoringQualityPanel', { getScoringQuality: id => id === 1 ? old.promise : fresh.promise }, { taskId: 1 })
  h.state.selectedIds.value = [10]; h.props.taskId = 2; await flush()
  fresh.resolve(qualityResult(2)); await flush()
  old.resolve(qualityResult(1)); await flush()
  assert.equal(h.state.data.value.task.id, 2)
  assert.deepEqual(h.state.selectedIds.value, [])
  assert.equal(h.state.loading.value, false)
})

test('quality request failure clears obsolete metrics', async t => {
  let fail = false
  const h = setup(t, 'ScoringQualityPanel', { getScoringQuality: async () => { if (fail) throw { userMessage: 'offline' }; return qualityResult(1) } }, { taskId: 1 })
  await flush(); assert.ok(h.state.data.value)
  fail = true; await h.state.load()
  assert.equal(h.state.data.value, null)
  assert.equal(h.state.error.value, 'offline')
})

test('quality selections and threshold are sent, selection survives comparison', async t => {
  const calls = []
  const h = setup(t, 'ScoringQualityPanel', { getScoringQuality: async (...args) => { calls.push(args); return qualityResult(1) } }, { taskId: 1 })
  await flush(); h.state.onSelection([{ id: 10 }]); h.state.tolerance.value = 8
  await h.state.load(h.state.selectedIds.value)
  assert.deepEqual(calls.at(-1), [1, 8, [10]])
  assert.deepEqual(h.state.selectedIds.value, [10])
  h.state.sampleSearch.value = 'missing'
  assert.equal(h.state.filteredSamples.value.length, 0)
  h.state.sampleSearch.value = 'synthetic'
  assert.equal(h.state.filteredSamples.value.length, 1)
})

test('unmounted quality response cannot repopulate old view', async t => {
  const late = deferred()
  const h = setup(t, 'ScoringQualityPanel', { getScoringQuality: () => late.promise }, { taskId: 1 })
  h.hooks.unmount(); late.resolve(qualityResult(1)); await flush()
  assert.equal(h.state.data.value, null)
})

test('backup polling preserves unsaved settings and records failures locally', async t => {
  let fail = false
  const h = setup(t, 'AutomaticBackupPanel', { getAutomaticBackup: async () => { if (fail) throw { userMessage: 'offline' }; return { data: settings } } })
  await h.hooks.mount(); h.state.form.retention = 9
  await h.state.poll()
  assert.equal(h.state.form.retention, 9)
  assert.equal(h.state.dirty.value, true)
  fail = true; await h.state.poll()
  assert.equal(h.state.error.value, 'offline')
})

test('backup failed save is not reported as success', async t => {
  const h = setup(t, 'AutomaticBackupPanel', { saveAutomaticBackup: async () => { throw { userMessage: 'read only' } } })
  await h.state.save()
  assert.equal(h.notices.at(-1)[0], 'error')
  assert.equal(h.state.saving.value, false)
})

test('diagnostics running state polls, completion stops polling', async t => {
  const h = setup(t, 'DiagnosticsPanel', { runDiagnostics: async () => ({ data: { state: 'running' } }), getDiagnostics: async () => ({ data: { state: 'completed', checks: [] } }) })
  await h.state.run()
  assert.equal(h.state.result.value.state, 'running')
  assert.equal(h.timers.size, 1)
  h.timers.clear(); await h.state.load()
  assert.equal(h.state.result.value.state, 'completed')
  assert.equal(h.timers.size, 0)
})
