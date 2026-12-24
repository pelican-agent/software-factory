# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Nothing is planned or built until the user has approved that exact design."""
import json
import unittest

from support import FactoryTest

ORCHESTRATOR = "factory-orchestrator"
PRINCIPAL = "factory-principal-engineer"


class DesignTest(FactoryTest):
    def setUp(self):
        super().setUp()
        self.start()
        self.factory("checks", "--baseline")

    def design_hash(self):
        return self.state()["design"]["checked"]

    def review(self, verdict):
        self.run_file("design-review/report.md", f"Design: {self.design_hash()}\nThe cache is not needed.\n")
        self.factory("record", "design-review", verdict)


class Approval(DesignTest):
    def test_plan_waits_for_approval(self):
        evals = str(self.run_dir / "evals.json")
        self.design()
        self.plan()
        self.refused("plan-ok", because="has not approved")
        self.assertFalse(self.allowed("Write", agent=ORCHESTRATOR, file_path=evals))
        self.answer_design()
        self.assertTrue(self.allowed("Write", agent=ORCHESTRATOR, file_path=evals))
        self.factory("plan-ok")

    def test_only_the_users_approve_counts(self):
        self.design()
        self.answer_design("Change it")
        self.answer_design("approve, but rename the table")
        self.answer_design(question="Approve lunch?")
        self.answer_design(session="another session")
        self.answer_design(agent="factory-worker")
        self.plan()
        self.refused("plan-ok", because="has not approved")

    def test_agents_cannot_forge_an_answer(self):
        self.assertFalse(self.allowed("Bash", command="python3 .factory/factory.py hook post < answer.json"))
        self.assertFalse(self.allowed("AskUserQuestion", questions=[], answers={"Approve this design?": "Approve"}))
        self.assertTrue(self.allowed("AskUserQuestion", questions=[]))

    def test_typed_approval(self):
        self.design()
        self.assertIn("type `/factory approve`", self.factory("design"))
        self.factory("needs-input", "approve the design")
        self.assertIn("approved design", self.type_command("Approve"))
        self.assertIsNone(self.state()["waiting"])
        self.assertIn("already approved", self.type_command("approve"))
        self.plan()
        self.factory("plan-ok")

    def test_typed_approval_counts_only_for_the_version_shown(self):
        self.design()
        self.assertIn("NOT approved", self.type_command("approve"))
        self.factory("design")
        self.design(reason="Changed after it was shown.")
        self.assertIn("NOT approved", self.type_command("approve"))
        self.assertIsNone(self.state()["design"]["approved"])
        self.factory("design")
        self.type_command("approve")
        self.assertTrue(self.state()["design"]["approved"])

    def test_approval_with_conditions_is_not_an_approval(self):
        self.design()
        self.factory("design")
        for typed in ("approve but rename the table", "approve the plan", "skip-logs please"):
            self.assertIn("Nothing was recorded", self.type_command(typed))
        self.assertIsNone(self.state()["design"]["approved"])
        self.assertFalse((self.repo / ".factory/runs/requests").exists() and any((self.repo / ".factory/runs/requests").iterdir()))

    def test_both_ways_are_offered(self):
        self.design()
        step = self.factory("next")
        self.assertIn("ask with AskUserQuestion", step)
        self.assertIn("by typing /factory approve", step)

    def test_changed_design_or_ask_needs_approval_again(self):
        self.approve()
        self.design(reason="A different reason.")
        self.plan()
        self.refused("plan-ok", because="has not approved")
        self.answer_design()
        self.run_file("requirements.md", "- AC1: app says new\n- AC2: other is untouched, and logged\n")
        self.refused("plan-ok", because="has not approved")

    def test_design_changed_after_the_code_blocks_the_pass(self):
        self.approve()
        self.plan()
        self.factory("plan-ok")
        self.factory("wave")
        self.write("src/app.txt", "new\n")
        self.factory("task-done", "T1")
        self.design(contracts="say(text) -> None")
        self.run_file("verifier/report.md", f"Code: {self.code()}\n")
        self.refused("record", "verifier", "PASS", because="has not approved")
        self.assertIn("Approve this design?", self.factory("next"))


class Review(DesignTest):
    def test_small_design_skips_the_principal_engineer(self):
        self.design()
        self.assertIn("Approve this design?", self.factory("next"))
        self.assertIn("Not run", self.factory("design"))

    def test_trigger_calls_the_principal_engineer_before_the_user(self):
        self.design(review_triggers=["data_migration"])
        self.assertIn(PRINCIPAL, self.factory("next"))
        self.hook("command", command_name="factory", command_args="approve")
        self.assertIsNone(self.state()["design"]["approved"])
        self.review("PASS")
        self.assertIn("schema or data migration", self.factory("design"))
        self.answer_design()
        self.assertTrue(self.state()["design"]["approved"])

    def test_user_can_ask_for_a_review(self):
        self.design()
        self.assertIn(PRINCIPAL, self.factory("request-review"))

    def test_disagreement_reaches_the_user_after_one_answer(self):
        self.design(review_triggers=["security"])
        self.review("FAIL")
        self.assertIn(ORCHESTRATOR, self.factory("next"))
        self.design(review_triggers=["security"], reason="Kept, because reads are slow.")
        self.assertIn(PRINCIPAL, self.factory("next"))
        self.review("FAIL")
        self.assertIn("Approve this design?", self.factory("next"))
        self.assertIn("The cache is not needed.", self.factory("design"))

    def test_review_of_an_earlier_design_does_not_count(self):
        self.design(review_triggers=["security"])
        self.run_file("design-review/report.md", f"Design: {self.design_hash()}\n")
        self.design(review_triggers=["security"], reason="Something else.")
        self.refused("record", "design-review", "PASS", because="not about the current state")

    def test_roles(self):
        report = str(self.run_dir / "design-review/report.md")
        self.assertTrue(self.allowed("Write", agent=PRINCIPAL, file_path=report))
        self.assertFalse(self.allowed("Write", agent=PRINCIPAL, file_path=str(self.run_dir / "design.json")))
        self.assertFalse(self.allowed("Write", agent=ORCHESTRATOR, file_path=report))
        self.assertFalse(self.allowed("Bash", agent=ORCHESTRATOR, command="python3 .factory/factory.py record design-review PASS"))
        self.assertTrue(self.allowed("Read", agent="factory-worker", file_path=str(self.run_dir / "design.json")))
        self.assertIn("block", self.hook("subagent-stop", agent=ORCHESTRATOR).stdout)
        self.design()
        self.assertEqual("", self.hook("subagent-stop", agent=ORCHESTRATOR).stdout)


class Validation(DesignTest):
    def test_incomplete_designs_are_refused(self):
        option = {"name": "A", "summary": "s", "tradeoffs": {"correctness": "x"}}
        for changes, because in (({"reason": ""}, "`reason`"), ({"options": []}, "`options`"), ({"options": [option]}, "tradeoffs"),
                                 ({"recommended": "B"}, "`recommended`"), ({"single_option_reason": ""}, "single_option_reason"),
                                 ({"review_triggers": 1}, "list of strings"), ({"review_triggers": [{}]}, "list of strings"),
                                 ({"review_triggers": ["vibes"]}, "vibes"), ({"files": "src"}, "`files`")):
            with self.subTest(changes=changes):
                self.run_file("design.json", {**json.loads(self.design_text()), **changes})
                self.refused("design-ok", because=because)

    def design_text(self):
        self.design()
        return (self.run_dir / "design.json").read_text()


if __name__ == "__main__":
    unittest.main()
