"""能力验证闭环的最小集成测试。"""

import asyncio
import os
import tempfile
import unittest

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
        defense = asyncio.run(capability_service.submit_defense(
            self.user_id, session["id"], answers, "AI提供了提示"
        ))
        self.assertTrue(defense["defense_passed"])
        self.assertEqual(defense["status"], "repair_pending")
        self.assertEqual(len(defense["review_items"]), 3)
        self.assertTrue(all(item["reference_answer"] for item in defense["review_items"]))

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
