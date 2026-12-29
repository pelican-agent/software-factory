# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""What an AI model decides is tried with a real one, and the report says so when it was not."""
import json
import unittest

from support import FactoryTest

LOCAL = {"id": "A1", "decides": "If the caller needs staff.", "real_model": "local", "how": "qwen on this machine; real calls use another model.",
         "good_enough": "At least 9 of 10 found, at most 1 of 10 false alarms."}
NONE = {"id": "A1", "decides": "If the caller needs staff.", "real_model": "none", "how": "Only a paid model exists and the user forbids it."}
# Stands for a program that asks a model: `model` holds its exit code, and no such file means that the model answers well.
ASKS = "echo x >> {RUN}/asked; test -f {RUN}/model && exit $(cat {RUN}/model); echo 'caught 10 of 10, false alarms 0 of 10'; grep -q new src/app.txt"
REAL = {"id": "E4", "category": "correctness", "covers": ["AC1", "A1"], "real_model": True, "cases": {"catch": 10, "ordinary": 10}, "run": ASKS}


class AiTest(FactoryTest):
    def approved(self, *decisions):
        self.start()
        self.factory("checks", "--baseline")
        self.approve(ai_decisions=list(decisions))
        self.plan()

    def add_eval(self, **changes):
        evals = json.loads((self.run_dir / "evals.json").read_text())
        evals["evals"] = [e for e in evals["evals"] if e["id"] != "E4"] + [{**REAL, **changes}]
        self.run_file("evals.json", evals)

    def built(self, *decisions):
        self.approved(*decisions)
        if decisions[0]["real_model"] != "none":
            self.add_eval()
        self.factory("plan-ok")
        self.write("src/app.txt", "new\n")
        self.factory("task-done", "T1")


class Design(AiTest):
    def test_a_design_has_to_say_what_an_ai_model_decides(self):
        self.start()
        for wrong, because in ((None, "needs `ai_decisions`"), ("none", "needs `ai_decisions`"), ([{"id": "A1"}], "each entry of `ai_decisions`"),
                               ([{**LOCAL, "good_enough": ""}], "`good_enough` unless it is none"), ([{**LOCAL, "real_model": "scripted"}], "each entry"),
                               ([{**LOCAL, "id": "F1"}], "each entry"), ([LOCAL, NONE], "must be unique")):
            with self.subTest(wrong=wrong):
                self.assertRaisesRegex(AssertionError, because, self.design, ai_decisions=wrong)

    def test_the_page_says_how_each_is_tested(self):
        self.start()
        self.factory("checks", "--baseline")
        self.design()
        self.assertNotIn("What an AI model decides", self.factory("design"))
        self.design(ai_decisions=[LOCAL, {**NONE, "id": "A2"}, {**LOCAL, "id": "A3", "real_model": "paid"}])
        page = self.factory("design")
        self.assertIn("**If the caller needs staff.** Tested with a real model on this machine: qwen on this machine; real calls use another model. "
                      "Good enough: At least 9 of 10 found", page)
        self.assertIn("**Not tested with a real model**: Only a paid model exists", page)
        self.assertIn("**Tested with a paid model**", page)
        self.assertRaisesRegex(AssertionError, "the limit is 500", self.design, ai_decisions=[{**LOCAL, "how": "word " * 500}])


class Plan(AiTest):
    def test_a_real_model_is_asked_about_ordinary_cases_too(self):
        self.approved(LOCAL)
        self.refused("plan-ok", because="A1 in `ai_decisions` is not covered by any eval with `real_model`: If the caller needs staff.")
        for changes, because in (({"real_model": False}, "E4 covers an AI decision, so it must ask a real model"),
                                 ({"cases": {"catch": 10, "ordinary": 9}}, "needs `cases` with at least 10 each"),
                                 ({"cases": {"catch": 30}}, "needs `cases`"), ({"cases": None}, "needs `cases`"),
                                 ({"covers": ["AC1"]}, "cover an entry of `ai_decisions`"),
                                 ({"type": "rubric", "question": "Good?"}, "It must be a command")):
            self.add_eval(**changes)
            self.refused("plan-ok", because=because)
        self.add_eval()
        self.factory("plan-ok")

    def test_an_untested_decision_needs_no_eval_and_allows_none(self):
        self.approved(NONE)
        self.add_eval()
        self.refused("plan-ok", because="cover an entry of `ai_decisions` that is tested")
        self.plan()
        self.factory("plan-ok")

    def test_a_model_that_does_not_answer_stops_the_plan(self):
        self.approved(LOCAL)
        self.add_eval()
        self.run_file("model", "3")
        self.refused("plan-ok", because="the real AI model doesn't answer (E4")
        self.assertFalse(self.state()["evals_hash"], "nothing is frozen yet")

    def test_a_later_slice_can_test_it(self):
        self.start()
        self.factory("checks", "--baseline")
        self.approve(ai_decisions=[LOCAL], slices=[{"id": name, "title": name, "goal": "g", "covers": [ac]} for name, ac in (("S1", "AC1"), ("S2", "AC2"))])
        self.plan()
        plan, evals = (json.loads((self.run_dir / name).read_text()) for name in ("plan.json", "evals.json"))
        plan["contracts"], plan["tasks"][0]["covers"] = {"S1": "none"}, ["AC1"]
        for e in evals["evals"]:
            e["covers"] = ["AC1"]
        self.run_file("plan.json", plan)
        self.run_file("evals.json", evals)
        self.assertIn("a later slice must still test with a real model: A1", self.factory("plan-ok"))


class Results(AiTest):
    def test_the_report_shows_what_the_real_model_did(self):
        self.built(LOCAL)
        asked = len((self.run_dir / "asked").read_text().split())
        self.factory("checks")
        self.assertIn("PASS  E4  [correctness]  exit 0  real AI model: caught 10 of 10, false alarms 0 of 10", self.factory("run-evals"))
        self.assertEqual(asked + 1, len((self.run_dir / "asked").read_text().split()), "it counts its own cases, so it runs once")
        report = self.finish()
        self.assertIn("**Verified and judged. Ready for your review.**", report)
        self.assertNotIn("No real AI model", report)
        self.assertIn("## Decided by an AI model\n\n- If the caller needs staff: qwen on this machine", report)
        self.assertIn("E4 pass: caught 10 of 10, false alarms 0 of 10", report)

    def test_too_many_wrong_answers_fail(self):
        self.built(LOCAL)
        self.run_file("model", "1")
        code = self.code()
        self.assertIn("FAIL  E4", self.factory("run-evals"))
        self.assertIn("launch factory-verifier", self.factory("next"))
        self.run_file("verifier/report.md", f"Code: {code}\n")
        self.refused("record", "verifier", "PASS", because="these evals fail: E4")

    def test_a_model_that_stops_answering_is_no_fault_of_the_code(self):
        self.built(LOCAL)
        self.run_file("model", "3")
        self.factory("checks")
        step = self.factory("run-evals")
        self.assertIn("the real AI model didn't answer (E4", step)
        self.assertNotIn("launch factory-verifier", step)
        (self.run_dir / "model").unlink()
        self.assertIn("launch factory-verifier", self.factory("run-evals"))

    def test_the_user_can_go_on_without_it_and_the_report_says_so_first(self):
        self.built(LOCAL)
        self.run_file("model", "3")
        self.factory("checks")
        out = self.factory("run-evals", "--without-model")
        self.assertIn("SKIP  E4", out)
        self.assertIn("launch factory-verifier", out)
        report = self.finish()
        self.assertIn("**No real AI model was tried for: If the caller needs staff. The tests", report[:700])
        self.assertIn("| E4 | correctness | FAIL | not run |", report)
        self.assertIn("**not tested with a real model.**", report)

    def test_a_decision_nobody_could_test_is_in_the_headline(self):
        self.built(NONE)
        self.assertIn("**No real AI model was tried for: If the caller needs staff.", self.finish()[:700])


if __name__ == "__main__":
    unittest.main()
