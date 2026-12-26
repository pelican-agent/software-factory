# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""A large request is built in slices: one approved design, and each slice planned, verified and graded on its own."""
import json
import unittest

from support import FactoryTest

ORCHESTRATOR = "factory-orchestrator"
CRITERIA = {"S1": ["AC1", "AC2"], "S2": ["AC3"], "S3": ["AC4"]}


def part(name, covers):
    return {"id": name, "title": f"part {name}", "goal": f"{name} works.", "covers": covers}


SLICES = [part(name, covers) for name, covers in CRITERIA.items()]


class SliceTest(FactoryTest):
    def begin(self, typed=None, limit=2, **design):
        self.edit_json(".factory/profile.json", max_criteria=limit)
        if typed:
            self.type_command(typed)
        self.start()
        self.run_file("requirements.md", "# Big\n" + "".join(f"- AC{number}: it does {number}\n" for number in range(1, 5)))
        self.baseline = self.factory("checks", "--baseline")
        if design:
            self.approve(**design)

    def slice_plan(self, name, **changes):
        """Add the tasks and evals of a slice: it writes src/<name>.txt."""
        covers = CRITERIA[name]
        plan, evals = ({"tasks": [], "contracts": {}}, {"evals": []}) if name == "S1" else (
            json.loads((self.run_dir / file).read_text()) for file in ("plan.json", "evals.json"))
        plan["tasks"].append({"id": f"{name}-T", "title": name, "goal": "write it", "files": [f"src/{name}.txt"], "done_when": "it is there",
                              "covers": covers, **changes.get("task", {})})
        plan["contracts"][name] = "none"
        self.run_file(f"evals/{name}.sh", f"grep -q good src/{name}.txt\n")
        evals["evals"] += [{"id": f"{name}-{category}", "category": category, "covers": changes.get("evals", covers), "run": f"sh {{RUN}}/evals/{name}.sh"}
                           for category in ("correctness", "edge_case", "end_to_end")]
        evals["evals"].append({"id": f"{name}-R", "category": "correctness", "type": "rubric", "covers": covers, "description": "d", "question": "Is it?"})
        self.run_file("plan.json", plan)
        self.run_file("evals.json", evals)

    def build_slice(self, name):
        self.slice_plan(name)
        self.factory("plan-ok")
        self.write(f"src/{name}.txt", "good\n")
        self.factory("task-done", f"{name}-T")

    def grade(self, name):
        self.verify()
        code = self.factory("run-evals").split("Code: ")[1].split()[0]
        self.run_file("judge/report.md", f"Code: {code}\nGood.\n")
        self.run_file("judge/grades.json", {"code": code, "requirements": [{"id": ac, "met": True, "evidence": "ran it"} for ac in CRITERIA[name]],
                                            "rubric": [{"id": f"{name}-R", "pass": True, "evidence": "read it"}]})
        self.factory("record", "judge", "PASS")

    def do_slice(self, name):
        self.build_slice(name)
        self.grade(name)


class Size(SliceTest):
    def test_the_user_hears_early_that_a_request_is_large(self):
        self.begin()
        self.assertIn("The request has 4 criteria, more than 2. Tell the user now", self.baseline)

    def test_a_small_request_is_not_cut(self):
        self.begin(limit=4)
        self.assertNotIn("Tell the user now", self.baseline)
        self.design()
        self.assertNotIn("## Slices", self.factory("design"))

    def test_a_large_design_needs_slices_or_a_reason(self):
        self.begin()
        self.run_file("design.json", self.small_design())
        self.refused("design-ok", because="4 criteria are too many to build and verify in one go; the limit is 2")
        self.design(one_slice_reason="The user insists.")
        self.assertIn("**All criteria are built in one go**, although there are more than the usual limit: The user insists.", self.factory("design"))

    def small_design(self):
        from approve_design import SMALL_DESIGN
        return SMALL_DESIGN

    def test_slices_must_fit_the_request(self):
        self.begin()
        for slices, because in (
                (SLICES[:1], "two or more"), ("S1", "two or more"), ([SLICES[0], {"id": "S2"}], "two or more"), ([SLICES[0], part("S 2", ["AC3"])], "two or more"),
                (SLICES[:2], "leave out: AC4"), ([*SLICES, part("S4", ["AC1"])], "cover a criterion twice: AC1"),
                ([*SLICES, part("S4", ["AC9"])], "unknown criteria: AC9"), ([part("S1", ["AC1", "AC2", "AC3"]), part("S2", ["AC4"])], "S1 has 3 criteria; the limit is 2"),
                ([part("S1", ["AC1", "AC2"]), part("S1", ["AC3", "AC4"])], "the same id twice: S1")):
            with self.subTest(because):
                self.run_file("design.json", {**self.small_design(), "slices": slices})
                self.refused("design-ok", because=because)
        self.design(slices=SLICES)
        self.assertIn("- **S1, part S1:** S1 works. (2 criteria)", self.factory("design"))
        self.assertIn("(2 criteria: AC1, AC2)", (self.run_dir / "design-details.md").read_text())

    def test_a_run_from_an_older_engine_has_no_limit(self):
        self.begin()
        state = self.state()
        del state["max_criteria"]
        self.run_file("state.json", state)
        self.design()


class Building(SliceTest):
    def test_a_whole_run(self):
        self.begin(slices=SLICES)
        self.assertIn("plan.json and .factory/runs/", self.factory("next"))
        self.assertIn("for slice S1 (part S1) of the approved design", self.factory("next"))
        self.build_slice("S1")
        checks = self.factory("checks")
        self.assertIn("Slice S1 (1 of 3), part S1: AC1, AC2.", checks)
        self.assertIn("Not built yet, so not a fault: S2 (AC3); S3 (AC4)", checks)
        self.grade("S1")
        self.assertIn("next-slice", self.factory("next"))
        self.refused("finish", because="slices are left: S2, S3")
        closed = self.factory("next-slice")
        self.assertIn("slice S1 is finished: S1 works. Tell the user", closed)
        self.assertIn("slice S2, 2 of 3 | round 0/3] NEXT: launch factory-orchestrator to add slice S2 (part S2)", closed)
        self.do_slice("S2")
        self.assertIn("Verified before, and must still work: S1\n", self.factory("run-evals"))
        self.factory("next-slice")
        self.do_slice("S3")
        self.refused("next-slice", because="no slice after this one")
        self.assertIn("finish", self.factory("next"))
        report = self.factory("finish")
        self.assertIn("**Verified and judged. Ready for your review.**", report)
        for name in CRITERIA:
            self.assertIn(f"- {name}, part {name}: verified and graded", report)
            self.assertIn(f"| {name}-correctness | correctness | FAIL | pass |", report)
            self.assertIn(f"| {name}-R (rubric) | correctness | - | pass |", report)

    def test_each_slice_says_what_it_cost(self):
        def used(name, output):
            path = self.temp / f"{name}.jsonl"
            path.write_text(json.dumps({"type": "assistant", "message": {"id": name, "model": "claude-x", "usage": {"output_tokens": output}}}))
            self.sh("python3", ".factory/factory.py", "hook", "subagent-stop", stdin=json.dumps({
                "session_id": "s", "cwd": str(self.repo), "agent_id": name, "agent_type": "factory-worker", "stop_hook_active": True, "agent_transcript_path": str(path)}))
        self.begin(slices=SLICES)
        self.do_slice("S1")
        used("a", 2000)
        self.assertIn("Used so far: about 10k tokens, counted as plain input (worker 100%). This slice: about 10k.", self.factory("next-slice"))
        self.do_slice("S2")
        used("b", 1000)
        self.assertIn("Used so far: about 15k tokens, counted as plain input (worker 100%). This slice: about 5k.", self.factory("next-slice"))

    def test_an_interrupted_call_can_be_repeated(self):
        self.begin(slices=SLICES)
        self.do_slice("S1")
        self.run_file("slices/S1/verifier/report.md", "half a copy\n")
        self.factory("next-slice")
        self.assertIn("Code: ", (self.run_dir / "slices/S1/verifier/report.md").read_text())
        self.assertFalse((self.run_dir / "judge/grades.json").exists())

    def test_personalised_tests_wait_for_the_last_slice(self):
        self.write(".factory/flows/order.json", {"name": "order", "description": "d", "writes": False, "start": "exit 1", "ready": "/health",
                                                 "base_url": "http://127.0.0.1:9", "headers": {}, "steps": [{"http": "GET /x", "expect": 200}]})
        self.begin("--flows order Big", slices=[part("S1", ["AC1", "AC2"]), part("S2", ["AC3", "AC4"])])
        self.build_slice("S1")
        self.assertNotIn("personalised", self.factory("next"))
        self.assertIn("The personalised tests run with the last slice.", self.factory("checks"))
        self.grade("S1")
        self.factory("next-slice")
        self.slice_plan("S2", task={"covers": ["AC3", "AC4"]}, evals=["AC3", "AC4"])
        self.factory("plan-ok")
        self.write("src/S2.txt", "good\n")
        self.factory("task-done", "S2-T")
        self.assertIn("personalised tests the user asked for: order", self.factory("next"))
        self.run_file("verifier/report.md", f"Code: {self.code()}\n")
        self.refused("record", "verifier", "PASS", because="asked for personalised tests")

    def test_a_later_slice_cannot_break_an_earlier_one(self):
        self.begin(slices=SLICES)
        self.do_slice("S1")
        self.factory("next-slice")
        self.build_slice("S2")
        self.write("src/S1.txt", "broken\n")
        self.verify()
        self.assertIn("FAIL  S1-correctness", self.factory("run-evals"))
        code = self.code()
        self.run_file("judge/report.md", f"Code: {code}\n")
        self.run_file("judge/grades.json", {"code": code, "requirements": [{"id": "AC3", "met": True, "evidence": "x"}], "rubric": [{"id": "S2-R", "pass": True, "evidence": "x"}]})
        self.refused("record", "judge", "PASS", because="eval S1-correctness failed")

    def test_evals_of_a_finished_slice_stay_as_they_were(self):
        self.begin(slices=SLICES)
        self.do_slice("S1")
        self.factory("next-slice")
        self.slice_plan("S2")
        script, evals = self.run_dir / "evals/S1.sh", json.loads((self.run_dir / "evals.json").read_text())
        self.run_file("evals/S1.sh", "true\n")
        self.refused("plan-ok", because="eval file S1.sh of an earlier slice changed or is gone")
        script.unlink()
        self.refused("plan-ok", because="eval file S1.sh of an earlier slice changed or is gone")
        self.run_file("evals/S1.sh", "grep -q good src/S1.txt\n")
        self.run_file("evals.json", {"evals": [{**evals["evals"][0], "run": "true"}, *evals["evals"][2:]]})
        self.refused("plan-ok", because="eval S1-correctness of an earlier slice changed or is gone")
        self.run_file("evals.json", evals)
        self.factory("plan-ok")

    def test_an_earlier_eval_can_be_corrected_on_record(self):
        self.begin(slices=SLICES)
        self.do_slice("S1")
        self.factory("next-slice")
        self.build_slice("S2")
        self.run_file("evals/S1.sh", "grep -qi good src/S1.txt\n")
        self.refused("run-evals", because="changed after they were frozen")
        self.factory("amend-evals", "--reason", "Case does not matter.")
        self.grade("S2")
        self.learn()
        self.factory("next-slice")
        self.slice_plan("S3")
        self.factory("plan-ok")

    def test_a_plan_covers_its_own_slice(self):
        self.begin(slices=SLICES)
        self.slice_plan("S1", task={"covers": ["AC1"]})
        self.refused("plan-ok", because="AC2 is not covered by any task")
        self.slice_plan("S1", task={"covers": ["AC1", "AC2", "AC3"]})
        self.refused("plan-ok", because="task S1-T covers AC3, which belongs to slice S2. Plan only S1 now")
        self.slice_plan("S1")
        self.run_file("plan.json", {**json.loads((self.run_dir / "plan.json").read_text()), "contracts": {}})
        self.refused("plan-ok", because="plan.json needs `contracts`")
        self.slice_plan("S1")
        self.factory("plan-ok")

    def test_every_slice_needs_its_own_kinds_of_evals(self):
        self.begin(slices=SLICES)
        self.do_slice("S1")
        self.factory("next-slice")
        self.slice_plan("S2")
        evals = json.loads((self.run_dir / "evals.json").read_text())["evals"]
        self.run_file("evals.json", {"evals": [each for each in evals if each["id"] != "S2-end_to_end"]})
        self.refused("plan-ok", because="no command eval in category end_to_end")
        self.write("src/S2.txt", "good\n")
        self.run_file("evals.json", {"evals": evals})
        self.refused("plan-ok", because="every eval already passes")

    def test_a_slice_has_to_pass_before_the_next_one(self):
        self.begin(slices=SLICES)
        self.build_slice("S1")
        self.refused("next-slice", because="verifier has not passed")
        self.grade("S1")
        self.write("src/S1.txt", "good, then edited\n")
        self.refused("next-slice", because="verifier has not passed")
        self.assertFalse(self.allowed("Bash", agent=ORCHESTRATOR, command="python3 .factory/factory.py next-slice"))

    def test_repair_rounds_and_lessons_are_counted_for_each_slice(self):
        self.begin(slices=SLICES)
        self.build_slice("S1")
        self.run_file("verifier/report.md", f"Code: {self.code()}\nBroken.\n")
        self.factory("record", "verifier", "FAIL")
        self.factory("rework")
        plan = json.loads((self.run_dir / "plan.json").read_text())
        plan["tasks"].append({"id": "R1-1", "title": "fix", "goal": "g", "files": ["src/S1.txt"], "done_when": "d"})
        self.run_file("plan.json", plan)
        self.factory("plan-ok")
        self.write("src/S1.txt", "good again\n")
        self.factory("task-done", "R1-1")
        self.grade("S1")
        self.refused("next-slice", because="memory has not run")
        self.learn()
        self.assertIn("round 0/3", self.factory("next-slice"))
        self.do_slice("S2")
        self.assertIn("next-slice", self.factory("next"), "nothing went wrong in this slice, so no memory agent")

    def test_a_new_design_keeps_the_finished_slices(self):
        self.begin(slices=SLICES)
        self.do_slice("S1")
        self.factory("next-slice")
        self.run_file("design.json", {**json.loads((self.run_dir / "design.json").read_text()), "slices": [SLICES[1], SLICES[0], SLICES[2]]})
        self.refused("design-ok", because="must stay first and as they are: S1")
        self.approve(slices=[SLICES[0], part("S2", ["AC3", "AC4"])])
        self.assertIn("slice S2, 2 of 2", self.factory("next"))

    def test_the_diff_of_a_slice(self):
        self.begin(slices=SLICES)
        self.do_slice("S1")
        self.assertIn("+good", self.factory("diff", "--slice"))
        self.factory("next-slice")
        self.assertEqual("", self.factory("diff", "--slice"))
        self.build_slice("S2")
        self.write("src/S1.txt", "good\nand more\n")
        self.write("src/other.txt", "changed\n")
        changes = self.factory("diff", "--slice")
        self.assertIn("--- a/src/S1.txt\n+++ b/src/S1.txt\n@@ -1 +1,2 @@\n good\n+and more\n", changes)
        self.assertIn("-other\n+changed", changes)
        (self.repo / "src/S1.txt").unlink()
        self.assertIn("-good", self.factory("diff", "--slice"))
        self.assertEqual("src/S1.txt\nsrc/S2.txt\nsrc/other.txt\n", self.factory("diff", "--slice", "--names"))

    def test_changes_of_the_principal_engineer_are_tested_by_the_last_slice(self):
        self.begin()
        self.design(slices=SLICES, review_triggers=["security"])
        self.run_file("design-review/report.md", f"Design: {self.state()['design']['checked']}\n")
        self.run_file("design-review/fixes.json", {"fixes": [{"problem": "p", "change": "c", "check": "k"}]})
        self.factory("record", "design-review", "CHANGES")
        self.approve(slices=SLICES, review_triggers=["security"], reason="With the change.")
        self.slice_plan("S1")
        self.assertIn("a later slice must still test: F1", self.factory("plan-ok"))
        self.write("src/S1.txt", "good\n")
        self.factory("task-done", "S1-T")
        self.grade("S1")
        self.learn()
        self.factory("next-slice")
        self.assertIn("no test covers yet: F1", self.factory("finish", "--stop-here"))


class Stopping(SliceTest):
    def test_after_the_slice_that_just_passed(self):
        self.begin(slices=SLICES)
        self.do_slice("S1")
        report = self.factory("finish", "--stop-here")
        self.assertIn("Verified and judged up to slice S1. Not built, because you stopped here: S2, S3.", report)
        self.assertIn("- S1, part S1: verified and graded", report)
        self.assertIn("- S2, part S2: **not built**", report)

    def test_before_the_next_slice_is_built(self):
        self.begin(slices=SLICES)
        self.do_slice("S1")
        self.factory("next-slice")
        self.slice_plan("S2")
        self.factory("plan-ok")
        report = self.factory("finish", "--stop-here")
        self.assertIn("up to slice S1. Not built, because you stopped here: S2, S3.", report)
        self.assertNotIn("S2, part S2: verified", report)

    def test_with_commit_everything_built_goes_on_one_branch(self):
        self.begin("--commit Big", slices=SLICES)
        self.do_slice("S1")
        self.factory("next-slice")
        self.do_slice("S2")
        self.assertIn("Committed to `factory/change-app`", self.factory("finish", "--stop-here"))
        self.assertEqual("src/S1.txt\nsrc/S2.txt", self.git("diff", "--name-only", "HEAD~1", "HEAD"))

    def test_not_in_the_middle_of_a_slice(self):
        self.begin(slices=SLICES)
        self.do_slice("S1")
        self.factory("next-slice")
        self.build_slice("S2")
        self.refused("finish", "--stop-here", because="verifier has not passed")
        report = self.factory("abort", "--reason", "The user stopped.")
        self.assertIn("- S1, part S1: verified and graded", report)
        self.assertIn("- S2, part S2: **not finished**", report)
        self.assertIn("| S1-correctness | correctness | FAIL | pass |", report)

    def test_not_before_the_first_slice(self):
        self.begin(slices=SLICES)
        self.refused("finish", "--stop-here", because="tasks not finished")


if __name__ == "__main__":
    unittest.main()
