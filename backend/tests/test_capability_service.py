"""能力验证闭环的最小集成测试。"""

import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import database
from services import capability_service
from tests.test_judge_service import CORRECT_SOLUTION


class CapabilityLoopTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        database.DATABASE_PATH = os.path.join(self.temp_dir.name, "capability-test.db")
        database.init_db()
        conn = database.get_db()
        cursor = conn.execute(
            "INSERT INTO users (username, password_hash, nickname) VALUES ('capability-test', 'x', '测试学生')"
        )
        self.user_id = cursor.lastrowid
        conn.commit()
        conn.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    @staticmethod
    def correct_code():
        return CORRECT_SOLUTION

    def test_code_defense_repair_report_loop(self):
        session = capability_service.start_session(self.user_id, "1-1")
        capability_service.record_events(self.user_id, session["id"], [
            {"type": "edit", "payload": {"delta": 42, "length": 900}},
            {"type": "run", "payload": {"passed": False, "failed": 1}},
            {"type": "run", "payload": {"passed": True, "failed": 0}},
            {"type": "submit", "payload": {"source": "code"}},
        ])

        passed = capability_service.mark_code_passed(self.user_id, session["id"], self.correct_code())
        self.assertEqual(passed["status"], "defense_pending")
        self.assertEqual(len(passed["defense_questions"]), 3)
        self.assertIn("source", passed["defense_questions"][0])
        self.assertNotEqual(passed["mutation_code"], self.correct_code())

        answers = [
            {"question_id": "q1", "answer": "build_chat_messages 的输入参数是系统提示和用户文本；处理步骤是类型校验、清理空白和构造消息，输出并返回消息列表。"},
            {"question_id": "q2", "answer": "if 分支用于拒绝空字符串和错误类型；去掉后非法输入不会失败，私有错误用例会失败。"},
            {"question_id": "q3", "answer": "面对异常或边界输入，我会在入口校验层增加保护，明确修改位置，并补充测试用例验证 ValueError 和返回结构。"},
        ]
        ai_result = {
            "score": 88,
            "hit_points": ["核心流程", "边界条件"],
            "missing_points": [],
            "feedback": "回答结合了代码流程，可以继续补充工程取舍。",
            "reference_answer": "标准答案结合具体函数说明输入校验、处理步骤、返回结果和边界条件。",
        }
        with patch.object(
            capability_service,
            "call_llm",
            new=AsyncMock(return_value=__import__("json").dumps(ai_result, ensure_ascii=False)),
        ):
            defense = asyncio.run(capability_service.submit_defense(
                self.user_id, session["id"], answers, "AI提供了提示"
            ))
            self.assertTrue(defense["defense_passed"])
            self.assertEqual(defense["status"], "repair_pending")
            self.assertEqual(defense["defense_grading_status"], "pending")
            asyncio.run(capability_service.grade_defense_answers(self.user_id, session["id"]))
            defense = capability_service.get_session(self.user_id, session["id"])
            review = asyncio.run(capability_service.get_session_review(self.user_id, session["id"]))
        self.assertEqual(defense["status"], "repair_pending")
        self.assertEqual(defense["defense_grading_status"], "completed")
        self.assertEqual(len(review["review_items"]), 3)
        self.assertTrue(all(item["reference_answer"] for item in review["review_items"]))

        conn = database.get_db()
        persisted_defense = conn.execute(
            "SELECT defense_score, defense_answers_json FROM capability_sessions WHERE id = ?",
            (session["id"],),
        ).fetchone()
        conn.execute(
            """INSERT INTO code_submissions
               (user_id, exercise_id, code, passed, total, score, verified)
               VALUES (?, '1-1', ?, 1, 4, 100, 0)""",
            (self.user_id, self.correct_code()),
        )
        conn.commit()
        conn.close()
        self.assertGreaterEqual(persisted_defense["defense_score"], 60)
        self.assertIn("reference_answer", persisted_defense["defense_answers_json"])

        repaired = capability_service.submit_repair(
            self.user_id,
            session["id"],
            self.correct_code(),
            "故障根因是关键返回值被改成空值，导致测试读取不到字典；我恢复了返回表达式并重新运行全部用例。",
        )
        self.assertFalse(repaired["verified"])
        self.assertEqual(repaired["status"], "variant_pending")
        self.assertEqual(repaired["report"]["verdict"], "能力已验证")
        self.assertGreaterEqual(repaired["report"]["total_score"], 60)

        variant_code = self.correct_code() + """

def build_openai_messages(system_prompt, user_input):
    if not isinstance(system_prompt, str) or not isinstance(user_input, str):
        raise ValueError("输入必须是字符串")
    system_prompt = system_prompt.strip()
    user_input = user_input.strip()
    if not system_prompt or not user_input:
        raise ValueError("输入不能为空")
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_input},
    ]
"""
        variant = capability_service.submit_variant(
            self.user_id, session["id"], variant_code,
        )
        self.assertTrue(variant["variant_passed"])
        self.assertEqual(variant["status"], "verified")
        self.assertEqual(variant["report"]["dimensions"]["变式迁移"], 100)
        self.assertIn("代码正确性", variant["report"]["dimensions"])

        conn = database.get_db()
        row = conn.execute(
            "SELECT verified FROM code_submissions WHERE user_id = ? AND exercise_id = '1-1'",
            (self.user_id,),
        ).fetchone()
        mastery = conn.execute(
            "SELECT explanation_score, transfer_score FROM knowledge_mastery WHERE user_id = ?",
            (self.user_id,),
        ).fetchone()
        conn.close()
        self.assertEqual(row["verified"], 1)
        self.assertGreaterEqual(mastery["explanation_score"], 60)
        self.assertEqual(mastery["transfer_score"], 100)

    def test_scored_defense_unlocks_repair_even_below_sixty(self):
        session = capability_service.start_session(self.user_id, "1-1")
        capability_service.mark_code_passed(self.user_id, session["id"], self.correct_code())
        answers = [
            {"question_id": "q1", "answer": "我结合输入、处理和输出说明当前函数。"},
            {"question_id": "q2", "answer": "这个分支用于拦截非法输入，删除会使边界用例失败。"},
            {"question_id": "q3", "answer": "AIMessage 用 content 保存正文，也能携带响应元数据。"},
        ]
        ai_result = {
            "score": 35,
            "hit_points": ["已作答"],
            "missing_points": ["缺少具体代码细节"],
            "feedback": "需要结合函数和变量补充说明。",
            "reference_answer": "应结合当前代码完整解释考察要点。",
        }
        with patch.object(
            capability_service,
            "call_llm",
            new=AsyncMock(return_value=__import__("json").dumps(ai_result, ensure_ascii=False)),
        ):
            result = asyncio.run(capability_service.submit_defense(
                self.user_id, session["id"], answers, "未使用提示",
            ))
            self.assertEqual(result["defense_grading_status"], "pending")
            asyncio.run(capability_service.grade_defense_answers(self.user_id, session["id"]))
            result = capability_service.get_session(self.user_id, session["id"])
            review = asyncio.run(capability_service.get_session_review(self.user_id, session["id"]))

        self.assertEqual(result["defense_score"], 35)
        self.assertEqual(result["status"], "repair_pending")
        self.assertEqual(result["defense_grading_status"], "completed")
        self.assertTrue(all(item["graded_by"] == "ai" for item in review["review_items"]))

    def test_defense_submit_unlocks_repair_when_ai_grading_fails(self):
        session = capability_service.start_session(self.user_id, "1-1")
        capability_service.mark_code_passed(self.user_id, session["id"], self.correct_code())
        answers = [
            {"question_id": "q1", "answer": "输入经过校验和清理后构造成消息列表。"},
            {"question_id": "q2", "answer": "分支用于拒绝非法输入，删除后边界用例会失败。"},
            {"question_id": "q3", "answer": "AIMessage 同时保存正文和响应元数据。"},
        ]

        result = asyncio.run(capability_service.submit_defense(
            self.user_id, session["id"], answers, "未使用提示",
        ))
        self.assertTrue(result["defense_passed"])
        self.assertEqual(result["status"], "repair_pending")
        self.assertEqual(result["defense_grading_status"], "pending")

        with patch.object(
            capability_service,
            "call_llm",
            new=AsyncMock(side_effect=ValueError("未配置 API Key")),
        ):
            asyncio.run(capability_service.grade_defense_answers(self.user_id, session["id"]))

        retriable = capability_service.get_session(self.user_id, session["id"])
        self.assertEqual(retriable["status"], "repair_pending")
        self.assertEqual(retriable["defense_grading_status"], "pending")

    def test_repair_submission_unlocks_variant_even_when_tests_fail(self):
        session = capability_service.start_session(self.user_id, "1-1")
        conn = database.get_db()
        conn.execute(
            """UPDATE capability_sessions
               SET status = 'repair_pending', code_score = 100, defense_score = 35,
                   mutation_description = '测试故障'
               WHERE id = ?""",
            (session["id"],),
        )
        conn.commit()
        conn.close()

        result = capability_service.submit_repair(
            self.user_id,
            session["id"],
            "def build_chat_messages(system_prompt, user_input):\n    return []\n",
            "我检查了消息构造流程并尝试恢复返回值，但当前提交仍有测试用例没有通过。",
        )

        self.assertFalse(result["repair_passed"])
        self.assertTrue(result["repair_completed"])
        self.assertEqual(result["status"], "variant_pending")
        self.assertFalse(result["verified"])
        self.assertLess(result["repair_score"], 100)
        persisted = capability_service.get_session(self.user_id, session["id"])
        self.assertEqual(persisted["status"], "variant_pending")
        self.assertFalse(persisted["report"]["repair_evidence"]["tests_passed"])

    def test_variant_submission_is_saved_and_completes_even_with_low_score(self):
        session = capability_service.start_session(self.user_id, "1-1")
        conn = database.get_db()
        conn.execute(
            """UPDATE capability_sessions
               SET status = 'variant_pending', code_score = 100, defense_score = 35,
                   repair_score = 100, process_score = 60, report_json = '{}',
                   variant_scenario = '测试变式'
               WHERE id = ?""",
            (session["id"],),
        )
        conn.commit()
        conn.close()

        result = capability_service.submit_variant(
            self.user_id,
            session["id"],
            self.correct_code(),  # 未定义变式目标函数，因此得到低分
        )

        self.assertFalse(result["variant_passed"])
        self.assertTrue(result["variant_completed"])
        self.assertEqual(result["variant_score"], 0)
        self.assertEqual(result["status"], "verified")
        self.assertTrue(result["verified"])

    def test_learning_events_are_persisted(self):
        session = capability_service.start_session(self.user_id, "1-1")
        recorded = capability_service.record_events(self.user_id, session["id"], [
            {"type": "edit", "payload": {"length": 120, "source": "solution.py"}},
            {"type": "hint", "payload": {"stage_id": "implementation", "level": 2}},
            {"type": "stage_check", "payload": {
                "stage_id": "implementation", "passed": False, "failed": 2,
            }},
        ])
        self.assertEqual(recorded["recorded"], 3)
        conn = database.get_db()
        count = conn.execute(
            "SELECT COUNT(*) AS count FROM capability_events WHERE session_id = ?",
            (session["id"],),
        ).fetchone()["count"]
        conn.close()
        self.assertEqual(count, 4)


if __name__ == "__main__":
    unittest.main()
