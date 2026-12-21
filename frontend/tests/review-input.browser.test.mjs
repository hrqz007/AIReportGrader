import { readFileSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { parse as parseJavaScript } from '@babel/parser'
import { compileScript, compileStyle, parse } from '@vue/compiler-sfc'

const root = fileURLToPath(new URL('../', import.meta.url))
const modules = {
  vue: 'window.Vue', 'vue-router': 'window.RouterMock', 'element-plus': 'window.ElementPlus',
  '@element-plus/icons-vue': 'window.ElementPlusIconsVue', '@/api/client': 'window.TestApi',
  '@/utils/taskStatus': 'window.TestStatus', '@/composables/useActionNotice': 'window.TestNotice'
}

function component(file, name, exposed = '') {
  let source = readFileSync(`${root}src/${file}`, 'utf8')
  if (exposed) source = source.replace('</script>', `\ndefineExpose({${exposed}})\n</script>`)
  const { descriptor } = parse(source)
  let code = compileScript(descriptor, { id: name, inlineTemplate: true, genDefaultAs: name }).content
  const ast = parseJavaScript(code, { sourceType: 'module' })
  for (const node of ast.program.body.filter((item) => item.type === 'ImportDeclaration').reverse()) {
    const replacement = node.specifiers.map((specifier) => {
      const base = modules[node.source.value]
      if (!base) return `const ${specifier.local.name} = { render: () => null };`
      return `const ${specifier.local.name} = ${base}.${specifier.imported?.name || 'default'};`
    }).join('\n')
    code = code.slice(0, node.start) + replacement + code.slice(node.end)
  }
  return {
    code: `(function(){${code}\nwindow.${name} = ${name};})()`,
    css: descriptor.styles.map((style) => compileStyle({ source: style.content, id: name }).code).join('\n')
  }
}

test('real Element Plus score inputs and responsive shell with local-only mocked data', () => {
  const review = component('views/ReviewView.vue', 'ReviewView', 'detail, scoreRows, reviewRows, selectedTask, buildScoreRows, activeTab, activeScoreTab')
  const dashboard = component('views/DashboardView.vue', 'DashboardView')
  const app = component('App.vue', 'AppShell')
  const result = spawnSync(process.env.PLAYWRIGHT_PYTHON || 'python', ['-X', 'utf8', fileURLToPath(new URL('./review-input.browser.py', import.meta.url))], {
    input: JSON.stringify({ root, components: [review, dashboard, app] }), encoding: 'utf8', timeout: 90000
  })
  process.stdout.write(result.stdout || '')
  assert.equal(result.status, 0, result.stderr || result.error?.message)
})
