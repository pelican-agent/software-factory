# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""A wrong sentence in a document is corrected where it stands and costs no repair round."""
import json
import unittest

from support import FactoryTest

OLD, NEW = "No caller is ever lost.", "A caller is lost if the database fails."
FIX = {"file": "docs/a.md", "problem": "The database can fail.", "old": OLD, "new": NEW}


class DocumentTest(FactoryTest):
    def built(self, check=None):
        self.write("docs/a.md", f"# A\r\n\r\n{OLD}\r\nCafé.\r\n")
        self.write("docs/link.md", "")
        self.write("prompt.txt", "Be kind.\n")
        (self.repo / "docs/link.md").unlink()
        (self.repo / "docs/link.md").symlink_to("a.md")
        self.git("add", "-A")
        self.git("commit", "-qm", "docs")
        if check:
            self.edit_json(".factory/profile.json", checks=[{"name": "test", "run": check, "timeout": 20}])
        self.build()
        self.code_before = self.code()
        self.factory("run-evals")

    def text(self):
        return (self.repo / "docs/a.md").read_bytes().decode()

    def fixes(self, who, *fixes):
        self.run_file(f"{who}/text-fixes.json", {"fixes": list(fixes)})

    def pass_verifier(self, *fixes):
        self.run_file("verifier/report.md", f"Code: {self.code_before}\nGood.\n")
        if fixes:
            self.fixes("verifier", *fixes)
        return self.factory("record", "verifier", "PASS")

    def pass_judge(self, code):
        self.run_file("judge/report.md", f"Code: {code}\nGood.\n")
        self.run_file("judge/grades.json", {"code": code, "requirements": [{"id": ac, "met": True, "evidence": "e"} for ac in ("AC1", "AC2")]})
        return self.factory("record", "judge", "PASS")


class ByTheVerifier(DocumentTest):
    def test_the_sentence_is_corrected_without_a_repair_round(self):
        self.built()
        self.assertIn("Corrected 1 sentences", self.pass_verifier(FIX))
        self.assertEqual(f"# A\r\n\r\n{NEW}\r\nCafé.\r\n", self.text())
        self.assertEqual("", self.hook("subagent-stop", agent="factory-verifier").stdout, "its verdict still holds")
        self.assertIn("factory.py checks`", self.factory("next"))
        self.assertIn("factory.py run-evals`", self.factory("checks"))
        out = self.factory("run-evals")
        self.assertIn("NEXT: launch factory-judge", out)
        self.assertIn("- docs/a.md: The database can fail.", self.factory("results"))
        self.pass_judge(out.split("Code: ")[1].split()[0])
        report = self.factory("finish")
        self.assertIn("- Repair rounds used: 0", report)
        self.assertIn(f"- `docs/a.md` (verifier): The database can fail. Now: {NEW}", report)
        self.assertTrue(list((self.repo / ".factory/runs").glob("*/verifier/text-fixes-round0.json")))

    def test_only_documents_and_only_exact_text(self):
        self.built()
        self.run_file("verifier/report.md", f"Code: {self.code_before}\nGood.\n")
        for change, because in (({"file": "src/app.txt", "old": "new"}, "not a document"), ({"file": "prompt.txt", "old": "Be kind."}, "not a document"),
                                ({"file": "../x.md"}, "not a document"), ({"file": "docs/none.md"}, "not a document"), ({"file": "docs/link.md"}, "not a document"),
                                ({"file": "docs/../docs/a.md"}, "not a document"), ({"file": "CLAUDE.md"}, "not a document"),
                                ({"file": ".claude/agents/x.md"}, "not a document"), ({"file": ".factory/roles/judge.md"}, "not a document"),
                                ({"old": "Nobody wrote this."}, "exactly once"), ({"old": "a"}, "exactly once"), ({"old": "\r\n"}, "must look like"),
                                ({"new": OLD}, "must differ"), ({"problem": ""}, "must look like")):
            with self.subTest(change=change):
                self.fixes("verifier", {**FIX, **change})
                self.refused("record", "verifier", "PASS", because=because)
                self.assertIn(OLD, self.text(), "a refusal changes nothing")
        self.fixes("verifier")
        self.refused("record", "verifier", "PASS", because="remove the file")

    def test_one_wrong_entry_stops_all(self):
        self.built()
        self.run_file("verifier/report.md", f"Code: {self.code_before}\nGood.\n")
        self.fixes("verifier", FIX, {**FIX, "file": "src/app.txt"})
        self.refused("record", "verifier", "PASS", because="not a document")
        self.assertIn(OLD, self.text())

    def test_two_sentences_of_one_file(self):
        self.built()
        self.pass_verifier(FIX, {**FIX, "old": "Café.", "new": "Café, closed on Monday."})
        self.assertEqual(f"# A\r\n\r\n{NEW}\r\nCafé, closed on Monday.\r\n", self.text())

    def test_a_fail_changes_no_document_and_leaves_nothing_for_the_next_agent(self):
        self.built()
        self.run_file("verifier/report.md", f"Code: {self.code_before}\nBroken.\n")
        self.fixes("verifier", FIX)
        self.factory("record", "verifier", "FAIL")
        self.assertIn(OLD, self.text())
        self.assertFalse((self.run_dir / "verifier/text-fixes.json").exists())
        self.assertTrue((self.run_dir / "verifier/text-fixes-round0.json").exists())
        self.assertIn("factory.py rework`", self.factory("next"))

    def test_a_check_that_reads_the_document_still_counts(self):
        self.built(check="grep -q 'No caller' docs/a.md")
        self.pass_verifier(FIX)
        step = self.factory("checks")
        self.assertIn("rework --reason \"these checks fail: test.", step)
        state = self.state()
        state["round"] = state["max_rounds"]
        self.run_file("state.json", state)
        self.assertIn("factory.py abort", self.factory("next"))

    def test_an_eval_that_reads_the_document_sends_it_back(self):
        self.built()
        evals = json.loads((self.run_dir / "evals.json").read_text())
        evals["evals"][1]["run"] = "grep -q 'No caller' docs/a.md"
        self.run_file("evals.json", evals)
        self.factory("amend-evals", "--reason", "x")
        self.factory("run-evals")
        self.pass_verifier(FIX)
        self.factory("checks")
        self.assertIn("NEXT: launch factory-verifier", self.factory("run-evals"))


class ByTheJudge(DocumentTest):
    def test_the_judge_passes_with_the_right_sentence(self):
        self.built()
        self.pass_verifier()
        self.fixes("judge", FIX)
        self.pass_judge(self.code_before)
        self.assertIn(NEW, self.text())
        self.refused("finish", because="run `factory.py checks` on the current code first")
        self.assertIn("factory.py checks`", self.factory("next"))
        self.assertIn("factory.py run-evals`", self.factory("checks"))
        self.assertIn("factory.py finish`", self.factory("run-evals"))
        self.assertIn(f"- `docs/a.md` (judge): The database can fail. Now: {NEW}", self.factory("finish"))

    def test_code_that_changes_afterwards_is_verified_again(self):
        self.built()
        self.pass_verifier(FIX)
        self.write("src/app.txt", "new and different\n")
        self.factory("checks")
        self.assertIn("launch factory-verifier", self.factory("run-evals"))


if __name__ == "__main__":
    unittest.main()
