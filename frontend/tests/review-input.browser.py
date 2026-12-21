import json
import sys
import tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


fixture = json.load(sys.stdin)
root = fixture['root']
output = Path(tempfile.mkdtemp(prefix='review-ui-browser-'))

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.route('**/*', lambda route: route.fulfill(path=root + 'public/favicon.png') if route.request.url.endswith('/favicon.png') else route.abort())
    page.set_content('<!doctype html><html><head><base href="http://fixture.invalid/"><title>Review UI fixture</title></head><body><div id="app"></div></body></html>')
    for script in ['vue/dist/vue.global.js', 'element-plus/dist/index.full.js', '@element-plus/icons-vue/dist/index.iife.js']:
        page.add_script_tag(path=root + 'node_modules/' + script)
    page.add_style_tag(path=root + 'node_modules/element-plus/dist/index.css')
    page.add_style_tag(path=root + 'src/styles/main.css')
    page.add_script_tag(content="""
      window.RouterMock = {
        useRoute: () => window.testRoute,
        onBeforeRouteLeave: fn => { window.leaveGuard = fn },
        onBeforeRouteUpdate: fn => { window.updateGuard = fn }
      };
      window.testRoute = Vue.reactive({ path: '/review', fullPath: '/review', meta: { title: '教师复核' }, query: {} });
      window.TestStatus = { isTaskActive: row => row.status === '进行中' };
      window.TestNotice = { useActionNotice: () => ({ actionNotice: Vue.ref(null), showNotice() {}, clearNotice() {} }) };
      const makeReport = (id, first = 16) => ({
        submission: { id, row_revision: 1, student_no: String(id), student_name: id === 11 ? 'B' : 'C', original_filename: 'report.pdf' },
        ai_scores: [{ rubric_item_id: 101, item_name: '第一项', max_score: 20, ai_score: first }, { rubric_item_id: 102, item_name: '第二项', max_score: 50, ai_score: 40 }],
        teacher_items: [], image_paths: []
      });
      window.fixtureReports = { 11: makeReport(11), 22: makeReport(22, 8) };
      const rows = [{ id: 11, student_name: 'B', review_status: '未复核' }, { id: 22, student_name: 'C', review_status: '未复核' }];
      window.TestApi = { api: {
        getReviewDetail: async id => ({ ok: true, data: structuredClone(fixtureReports[id]) }),
        listReviewSubmissions: async () => ({ ok: true, data: rows }),
        getReviewSummary: async () => ({ ok: true, data: { total: 2 } }),
        saveReviewScores: async (id, payload) => {
          const report = fixtureReports[id]; report.submission.row_revision++;
          report.teacher_items = structuredClone(payload.score_rows); report.teacher_score = { feedback: payload.overall_comment };
          return { ok: true, total_score: payload.score_rows.reduce((sum, row) => sum + row.teacher_score, 0) };
        },
        reviewOriginalPreviewUrl: () => 'about:blank',
        health: async () => ({ ok: true, database: 'C:/' + 'long-path/'.repeat(100), docx_preview_converter: { available: true } }),
        listGradingTasks: async () => ({ ok: true, data: Array.from({ length: 8 }, (_, i) => ({ id: i + 1, task_name: '实验报告批改任务 ' + (i + 1), course_name: '计算机系统', class_name: '教学班 A', experiment_name: '实验任务 ' + (i + 1), status: '进行中' })) }),
        getTaskSummary: async () => ({ ok: true, data: { student_count: 30, upload_count: 24, ai_done_count: 22, reviewed_count: 18 } })
      } };
    """)
    for component in fixture['components']:
        page.add_script_tag(content=component['code'])
        if component['css']:
            page.add_style_tag(content=component['css'])
    page.add_script_tag(content="""
      const mode = Vue.ref('review');
      window.showDashboard = () => { mode.value = 'dashboard'; testRoute.path = '/'; testRoute.fullPath = '/'; testRoute.meta.title = '工作台'; };
      const app = Vue.createApp(AppShell);
      app.use(ElementPlus);
      app.component('RouterView', { setup: () => () => Vue.h(mode.value === 'review' ? ReviewView : DashboardView, { ref: value => { window.editor = value } }) });
      app.component('RouterLink', { props: ['to'], setup: (props, { slots }) => () => Vue.h('a', { href: typeof props.to === 'string' ? props.to : '#' }, slots.default?.()) });
      app.config.globalProperties.$route = testRoute;
      app.config.globalProperties.$router = { push() {} };
      app.mount('#app');
      window.loadFixture = () => {
        editor.selectedTask = { id: 1, status: '进行中' };
        editor.detail = structuredClone(fixtureReports[11]); editor.buildScoreRows();
        editor.reviewRows = [{ id: 11, student_name: 'B' }, { id: 22, student_name: 'C' }];
        editor.activeTab = 'review';
      };
      loadFixture();
    """)

    detail_input = page.locator('.score-detail-card input[role="spinbutton"]')
    quick_input = page.get_by_role('spinbutton', name='第一项教师确认分', exact=True)
    expect(detail_input).to_have_value('16')
    detail_input.evaluate("element => { element.dataset.identity = 'same-editor'; }")
    detail_input.fill('17')
    detail_input.press('Tab')
    expect(quick_input).to_have_value('17')
    expect(detail_input).to_have_value('17')
    expect(detail_input).to_have_attribute('aria-valuenow', '17')
    expect(detail_input).to_have_attribute('data-identity', 'same-editor')
    page.get_by_role('tab', name='提交列表', exact=True).click()
    page.get_by_role('button', name='复核 C', exact=True).click()
    page.get_by_role('button', name='继续复核', exact=True).click()
    expect(page.locator('.el-message-box')).to_be_hidden()
    page.get_by_role('tab', name='评分复核', exact=True).click()
    expect(quick_input).to_have_value('17')
    expect(detail_input).to_have_value('17')
    expect(detail_input).to_have_attribute('aria-valuenow', '17')
    quick_input.fill('18')
    quick_input.press('Tab')
    expect(detail_input).to_have_value('18')
    expect(detail_input).to_have_attribute('aria-valuenow', '18')
    page.get_by_role('button', name='暂存复核分', exact=True).click()
    expect(detail_input).to_be_enabled()
    expect(detail_input).to_have_value('18')
    page.get_by_role('tab', name='2. 第二项', exact=True).click()
    expect(detail_input).to_have_value('40')
    expect(detail_input).to_have_attribute('aria-valuemax', '50')
    detail_input.fill('41')
    detail_input.press('Tab')
    expect(detail_input).to_have_value('41')
    expect(page.get_by_role('spinbutton', name='第二项教师确认分', exact=True)).to_have_value('41')
    page.screenshot(path=str(output / 'review-desktop.png'))

    page.get_by_role('tab', name='提交列表', exact=True).click()
    page.get_by_role('button', name='复核 C', exact=True).click()
    page.get_by_role('button', name='放弃修改并继续', exact=True).click()
    expect(page.locator('.el-message-box')).to_be_hidden()
    expect(detail_input).to_have_value('8')
    expect(detail_input).to_have_attribute('aria-valuemax', '20')
    detail_input.fill('9')
    detail_input.press('Tab')
    page.get_by_role('tab', name='提交列表', exact=True).click()
    page.get_by_role('button', name='复核 B', exact=True).click()
    page.get_by_role('button', name='继续复核', exact=True).click()
    expect(page.locator('.el-message-box')).to_be_hidden()
    page.get_by_role('tab', name='评分复核', exact=True).click()
    expect(detail_input).to_have_value('9')
    expect(quick_input).to_have_value('9')
    page.get_by_role('button', name='暂存复核分', exact=True).click()
    expect(detail_input).to_be_enabled()
    expect(detail_input).to_have_value('9')
    page.evaluate('showDashboard()')
    expect(page.get_by_role('heading', name='近期批改任务')).to_be_visible()
    expect(page.get_by_text('.doc / .docx / .pdf', exact=True)).to_be_visible()
    for width, height, name in [(1440, 1000, 'desktop'), (390, 844, 'mobile')]:
        page.set_viewport_size({'width': width, 'height': height})
        page.evaluate("document.querySelector('.app-main').scrollTop = 0")
        expect(page.get_by_role('heading', name='近期批改任务')).to_be_visible()
        # The matchMedia change event switches the sidebar after the viewport resize.
        if name == 'mobile':
            expect(page.get_by_role('button', name='打开导航', exact=True)).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Document overflow'
        assert page.evaluate("document.querySelector('.app-main').scrollWidth <= document.querySelector('.app-main').clientWidth"), 'Main overflow'
        page.screenshot(path=str(output / f'dashboard-{name}.png'))
    page.get_by_role('button', name='打开导航', exact=True).click()
    expect(page.get_by_role('button', name='关闭导航', exact=True)).to_be_visible()
    page.get_by_role('button', name='关闭导航', exact=True).click()
    assert not errors, errors
    print(json.dumps({'ok': True, 'screenshots': str(output), 'checks': ['dual-score-input', 'cancel-navigation', 'stable-input-identity', 'save-reload', 'rubric-aria-max', 'report-switch', 'dashboard-desktop-mobile-overflow', 'mobile-drawer']}, ensure_ascii=False))
    browser.close()
