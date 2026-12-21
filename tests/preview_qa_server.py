"""Isolated browser QA server with synthetic students and deterministic AI responses."""
from __future__ import annotations

import argparse
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8861)
    parser.add_argument("--teaching-support", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aigrader_browser_qa_") as directory:
        work = Path(directory)
        os.environ.update({
            "AIGRADER_DATA_DIR": str(work / "data"), "AIGRADER_DB_PATH": str(work / "data/app.db"),
            "AIGRADER_UPLOADS_DIR": str(work / "uploads"), "AIGRADER_EXPORTS_DIR": str(work / "exports"),
        })
        sys.path.insert(0, str(ROOT / "backend"))
        from app.main import app
        from app.db.database import execute
        from app.services import course_service as courses, class_service as classes, student_service as students
        from app.services import experiment_service as experiments, rubric_service as rubrics, grading_task_service as tasks
        from app.services import submission_service as submissions, scoring_service as scoring
        from docx import Document
        from PIL import Image, ImageDraw
        import uvicorn

        course = courses.create_course("计算机网络（界面验证数据）", "实验类课程", "2026-2027第一学期", "仅用于界面自动测试")
        klass = classes.create_class("2024级网络测试班", course_id=course)
        experiment = experiments.create_experiment(course, "实验一：网络连通性分析", experiment_requirements="记录网络拓扑、测试过程和结果分析。")
        rule_ids = []
        for name, maximum in [("实验报告结构", 20), ("实验过程与证据", 50), ("结果分析与反思", 30)]:
            rule_ids.append(rubrics.create_rubric_item(experiment, name, maximum))
        task = tasks.create_grading_task("网络连通性分析 · 第一轮（模拟数据）", course, klass, experiment)
        execute("INSERT INTO ai_provider_configs(provider_name, provider_type, base_url, api_key, text_model, vision_model, supports_vision, is_default, enabled) VALUES('界面测试桩（不调用外部服务）','openai_compatible','http://127.0.0.1:1','not-a-real-key','deterministic-test','deterministic-test',1,1,1)")
        image = Image.new("RGB", (720, 240), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 30, 700, 210), outline="#13809c", width=3)
        draw.text((40, 70), "SYNTHETIC NETWORK TEST: 5 packets sent, 5 received", fill="#153a47")
        picture = BytesIO()
        image.save(picture, format="PNG")
        picture.seek(0)
        for index in range(1, 7):
            number = f"202600{index:02d}"
            name = f"测试学生{index:02d}"
            student = students.create_course_student(course, klass, number, name)
            path = work / "uploads" / f"{number}_{name}.docx"
            document = Document()
            document.add_heading("网络连通性分析实验报告", 0)
            document.add_paragraph(f"姓名：{name} 学号：{number}")
            document.add_paragraph("实验目的：观察网络测试过程，分析连通性。以下均为界面验收使用的合成数据。")
            document.add_table(rows=1, cols=2).cell(0, 0).text = "测试结果：全部通过"
            picture.seek(0)
            document.add_picture(picture)
            document.add_paragraph("实验反思：需要进一步比较丢包、延迟与路由路径。")
            document.save(path)
            sub = submissions.create_submission(task, path.name, path, student_id=student, student_no=number,
                student_name=name, anonymous_id=f"S{index:03d}", match_status="已匹配")
            assert submissions.parse_submission(sub)["ok"]
            if index < 4:
                for rule in rubrics.list_rubric_items(experiment):
                    execute("INSERT INTO ai_scores(submission_id,task_id,rubric_item_id,item_name,max_score,ai_score,deduction_reason,confidence,need_teacher_review) VALUES(?,?,?,?,?,?,?,?,?)",
                        (sub,task,rule["id"],rule["item_name"],rule["max_score"],rule["max_score"] * .8,"模拟建议：补充结果对比与证据。","中",1))
                execute("UPDATE submissions SET ai_status='初评完成',ai_total_score=80,ai_prompt_version='synthetic-qa' WHERE id=?",(sub,))
                if args.teaching_support:
                    from app.services.review_service import save_teacher_scores
                    result = save_teacher_scores(sub, [{"rubric_item_id": rule["id"], "teacher_score": rule["max_score"] * (0.6 + index * .1)}
                        for rule in rubrics.list_rubric_items(experiment)], mark_completed=True)
                    assert result["ok"], result

        def fake_completion(config, messages, **kwargs):
            time.sleep(2)
            rows = [{"rubric_item_id": rule["id"], "item_name": rule["item_name"], "ai_score": rule["max_score"] * .8,
                "deduction_reason": "合成评分，仅用于界面测试。", "confidence": "中", "need_teacher_review": True}
                for rule in rubrics.list_rubric_items(experiment)]
            return {"ok": True, "content": json.dumps({"rubric_scores": rows}, ensure_ascii=False)}
        scoring.chat_completion_stream = fake_completion
        print(f"Synthetic QA only: {work}", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=args.port, use_colors=False, access_log=False)


if __name__ == "__main__":
    main()
