# 实验智评 V2 自动回归测试

本目录用于放置不会污染真实教学数据的自动化检查脚本。

## 核心链路测试

运行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run-smoke-regression.ps1
```

测试脚本会创建临时数据库、临时上传目录和临时导出目录，覆盖以下流程：

- 创建课程、教学班和课程名单副本
- 创建实验任务和评分标准
- 创建批改任务
- 上传并解析 `.docx` 实验报告
- 写入模拟 AI 分项评分结果
- 初始化并保存教师复核结果
- 生成成绩预览和班级分析预览
- 批量删除提交记录

脚本结束后会自动清理临时数据，不会改动 `backend/data/app.db`、`backend/uploads` 或 `backend/exports` 中的真实数据。

## 正式教学使用前针对性回归

以下命令从 V2 项目根目录分别运行。Python 测试使用临时数据库和目录；AI 调用使用 mock，不发送真实报告或消耗模型额度。不要在共享真实数据库的 Python 进程中导入并运行这些测试。

```powershell
runtime\python\python.exe tests\test_system_data_service.py -q
runtime\python\python.exe tests\test_scoring_review_consistency.py -q
runtime\python\python.exe tests\score_identity_export_regression_20260905.py
runtime\python\python.exe tests\scoring_spec_transaction_regression_20260905.py
runtime\python\python.exe tests\test_operational_safety.py
node --test frontend\tests\review-ui.test.mjs
node tests\frontend_jobs_regression.mjs
runtime\python\python.exe -m unittest discover -s tests -p test_teaching_support_features.py -q
runtime\python\python.exe -m unittest discover -s tests -p test_portable_package.py -q
node --test frontend\tests\teaching-support.test.mjs
runtime\python\python.exe -m compileall backend\app scripts tests -q
```

前端测试和构建需要开发环境的 Node.js 及 `frontend/node_modules`。格式验证需要可用的 LibreOffice，使用合成文件而非学生报告。

`frontend/tests/review-input.browser.test.mjs` 另用于真实 Element Plus 组件输入行为检查，需要 Python Playwright 和浏览器；可通过 `PLAYWRIGHT_PYTHON` 指定具备这些依赖的 Python。它不是上述纯逻辑测试的替代品。

`tests/preview_qa_server.py` 是隔离浏览器验证服务，默认使用临时目录、模拟学生和模拟 AI 返回，不能当正式系统使用。页面检查应连接这个服务，不要对真实教学数据库执行删除、恢复等测试操作。

## 便携版验收

源码仓库不含便携运行环境。运行上述 Python 测试时，可将命令中的 `runtime\python\python.exe` 替换为已安装后端依赖的 Python 3.11+ 解释器。构建便携包还需要本机已准备好 `runtime\python`、`runtime\libreoffice` 和构建完成的前端。

使用 `tests\verify_portable_release.py --archive <ZIP 文件> --output <新建验收目录>` 校验压缩包及文件清单。请确保 8000 端口空闲，输出目录尚不存在。脚本会在独立目录两次启动便携版，并用合成报告验证 DOC、DOCX 和 PDF 解析。
