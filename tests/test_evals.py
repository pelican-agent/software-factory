# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Evals run as soon as the code is built, and one that is wrong itself doesn't fail the code."""
import json
import sys
import unittest

from support import KIT, FactoryTest, attached_only

VERIFIER, JUDGE, ORCHESTRATOR = "factory-verifier", "factory-judge", "factory-orchestrator"
CHANCE = "n=$(cat {RUN}/n 2>/dev/null || echo 0); echo $((n+1)) > {RUN}/n; test $((n % 3)) -ne 1 && grep -q new src/app.txt"  # fails every third time


class EvalTest(FactoryTest):
    def built_with(self, run, code="new\n"):
        """A finished build whose edge case eval is `run`."""
        self.start()
        self.factory("checks", "--baseline")
        self.approve()
        self.plan()
        evals = json.loads((self.run_dir / "evals.json").read_text())
        evals["evals"][1]["run"] = run
        self.run_file("evals.json", evals)
        self.factory("plan-ok")
        self.write("src/app.txt", code)
        self.factory("task-done", "T1")

    def report(self, who, code, defects=""):
        self.run_file(f"{who}/report.md", f"Code: {code}\nVerdict.\n\n## Eval defect\n\n{defects}\n\n## Limits\n\nE3 was not judged.\n")

    def correct(self, run="true", which=1):
        evals = json.loads((self.run_dir / "evals.json").read_text())
        evals["evals"][which]["run"] = run
        self.run_file("evals.json", evals)

    def grades(self, code):
        self.run_file("judge/grades.json", {"code": code, "requirements": [{"id": ac, "met": True, "evidence": "e"} for ac in ("AC1", "AC2")]})


class Early(EvalTest):
    def test_checks_and_evals_run_before_the_verifier(self):
        self.built_with("true")
        self.assertIn("NEXT: run `python3 .factory/factory.py checks`", self.factory("next"))
        self.assertIn("NEXT: run `python3 .factory/factory.py run-evals`", self.factory("checks"))
        self.assertIn(f"NEXT: launch {VERIFIER}", self.factory("run-evals"))
        self.write("src/app.txt", "new, edited\n")
        self.assertIn("factory.py checks`", self.factory("next"))
        self.refused("results", because="checks have not run on the code as it is now")

    def test_failing_checks_need_no_verifier(self):
        self.built_with("true")
        self.factory("checks")
        state = self.state()
        state["checks"]["results"][0]["pass"] = False
        self.run_file("state.json", state)
        step = self.factory("next")
        self.assertIn("rework --reason \"these checks fail: test.", step)
        self.assertNotIn(VERIFIER, step)

    def test_new_evals_run_several_times_and_later_only_once(self):
        self.built_with("echo x >> {RUN}/count")
        before = len((self.run_dir / "count").read_text().split())
        self.factory("run-evals")
        self.assertEqual(before + 3, len((self.run_dir / "count").read_text().split()))
        self.factory("run-evals")
        self.assertEqual(before + 4, len((self.run_dir / "count").read_text().split()))

    def counted(self):
        """How often each eval ran since the last call, by the lines it wrote."""
        counts = {path.name: len(path.read_text().split()) for path in self.run_dir.glob("count-*")}
        for name in counts:
            (self.run_dir / name).unlink()
        return counts

    def test_only_a_corrected_eval_runs_several_times_again(self):
        self.built_with("true")
        evals = json.loads((self.run_dir / "evals.json").read_text())
        evals["evals"][1]["run"], evals["evals"][2]["run"] = "sh {RUN}/evals/a.sh", "sh {RUN}/evals/b.sh"
        self.run_file("evals.json", evals)
        for name in "ab":
            self.run_file(f"evals/{name}.sh", f"echo x >> $(dirname $0)/../count-{name}\n")
        self.run_file("evals/helper.sh", "one\n")
        self.factory("amend-evals", "--reason", "x")
        self.factory("run-evals")
        self.assertEqual({"count-a": 3, "count-b": 3}, self.counted())
        self.run_file("evals/a.sh", "echo x >> $(dirname $0)/../count-a # corrected\n")
        self.factory("amend-evals", "--reason", "x")
        self.factory("run-evals")
        self.assertEqual({"count-a": 3, "count-b": 1}, self.counted())
        self.run_file("evals/later.sh", "a new file that nobody used before\n")
        self.factory("amend-evals", "--reason", "x")
        self.factory("run-evals")
        self.assertEqual({"count-a": 1, "count-b": 1}, self.counted())
        self.run_file("evals/helper.sh", "two\n")
        self.factory("amend-evals", "--reason", "x")
        self.factory("run-evals")
        self.assertEqual({"count-a": 3, "count-b": 3}, self.counted(), "no command names the helper, so it may matter to all")

    def test_a_run_from_an_older_engine_goes_on(self):
        self.built_with("true")
        state = self.state()
        state["evals_tried"] = "one hash for all"
        self.run_file("state.json", state)
        self.factory("run-evals")

    def test_an_eval_that_depends_on_chance_fails(self):
        self.built_with(CHANCE)
        out = self.factory("run-evals")
        self.assertIn("FAIL  E2  [edge_case]  exit 1  passes 2 of 3 runs on the same code, so it depends on chance or time", out)

    def test_a_slow_eval_runs_once(self):
        sys.path.insert(0, str(KIT / ".factory"))
        import factory
        calls = []
        original, factory.run_cmd = factory.run_cmd, lambda *args: calls.append(args) or (0, 61)
        old_fingerprint, factory.fingerprint = factory.fingerprint, lambda: "x"
        self.addCleanup(setattr, factory, "run_cmd", original)
        self.addCleanup(setattr, factory, "fingerprint", old_fingerprint)
        run = type("R", (), {"dir": self.temp, "rel": "r"})()
        factory.execute_evals(run, "t", [{"id": "E1", "category": "c", "run": "x"}], often=["E1"])
        self.assertEqual(1, len(calls))

    def test_results_can_be_read_without_running_again(self):
        self.built_with("true")
        self.refused("results", because="Run `factory.py checks`")
        self.factory("checks")
        self.refused("results", because="Run `factory.py run-evals`")
        self.factory("run-evals")
        out = self.factory("results")
        self.assertIn("PASS  test", out)
        self.assertIn("PASS  E3", out)
        self.assertIn("Code: ", out)

    @attached_only
    def test_a_mac_stays_awake_only_for_the_command(self):
        sys.path.insert(0, str(KIT / ".factory"))
        import factory
        started = []
        original, factory.subprocess.Popen = factory.subprocess.Popen, lambda args, **_: started.append(args)
        self.addCleanup(setattr, factory.subprocess, "Popen", original)
        for platform, tool, wanted in (("darwin", "/usr/bin/caffeinate", 1), ("darwin", None, 0), ("linux", "/usr/bin/caffeinate", 0)):
            started.clear()
            old = factory.sys.platform, factory.shutil.which
            factory.sys.platform, factory.shutil.which = platform, lambda _, found=tool: found
            try:
                factory.stay_awake()
            finally:
                factory.sys.platform, factory.shutil.which = old
            self.assertEqual(wanted, len(started), (platform, tool))
            self.assertTrue(all("-w" in args for args in started), "it must end with the command")


class Faulty(EvalTest):
    def test_a_failing_eval_has_to_be_explained(self):
        self.built_with("false")
        code = self.code()
        self.factory("run-evals")
        self.report("verifier", code)
        self.refused("record", "verifier", "PASS", because="these evals fail: E2. Find out why")
        self.refused("record", "verifier", "PASS", "--faulty-evals", "E2", because="prove it for E2")
        self.refused("record", "verifier", "PASS", "--faulty-evals", "E2,E9", because="unknown evals: E9")
        self.report("verifier", code, "E2 always exits with 1.")
        self.refused("record", "verifier", "PASS", "--faulty-evals", "E2,E3", because="prove it for E3")
        self.factory("record", "verifier", "PASS", "--faulty-evals", "E2")

    def faulty_after_the_verifier(self):
        self.built_with("false")
        code = self.code()
        self.factory("run-evals")
        self.report("verifier", code, "E2 always exits with 1.")
        self.factory("record", "verifier", "PASS", "--faulty-evals", "E2")
        return code

    def test_it_is_corrected_without_a_repair_round(self):
        code = self.faulty_after_the_verifier()
        step = self.factory("next")
        self.assertIn(f"launch {ORCHESTRATOR} to correct only the faulty evals E2", step)
        self.refused("rework", because="no repair round is needed")
        self.assertIn("amend-evals", self.hook("subagent-stop", agent=ORCHESTRATOR).stdout)
        self.refused("amend-evals", "--reason", "x", because="same as before")
        self.correct()
        self.assertIn("run-evals`", self.factory("amend-evals", "--reason", "E2 always failed."))
        changes = self.factory("eval-changes")
        self.assertIn("Reason: E2 always failed.", changes)
        self.assertRegex(changes, r'(?m)^-.*"run": "false"')
        self.assertIn(f"NEXT: launch {JUDGE}", self.factory("run-evals"), "the verdict of the verifier still holds")
        self.report("judge", code)
        self.grades(code)
        self.factory("record", "judge", "PASS")
        self.learn()
        report = self.factory("finish")
        self.assertIn("- Repair rounds used: 0", report)
        self.assertIn("E2 always failed.", report)

    def test_only_the_named_evals_may_change(self):
        self.faulty_after_the_verifier()
        self.correct()
        self.correct("true", which=2)
        self.refused("amend-evals", "--reason", "x", because="only E2 may change in evals.json now; restore E3")
        self.assertIn("E2", self.factory("next"), "the refusal changed nothing")

    def test_the_judge_can_find_one_after_the_last_repair_round(self):
        self.built_with("true")
        code = self.code()
        self.factory("run-evals")
        self.report("verifier", code)
        self.factory("record", "verifier", "PASS")
        state = self.state()
        state["round"] = state["max_rounds"]
        self.run_file("state.json", state)
        self.report("judge", code, "E2 fails in 1 of 4 runs.")
        self.run_file("judge/grades.json", {"code": code, "requirements": [{"id": "AC2", "met": True, "evidence": "e"}]})
        self.refused("record", "judge", "FAIL", "--faulty-evals", "E2", because="AC1 not marked met")
        self.grades(code)
        self.factory("record", "judge", "FAIL", "--faulty-evals", "E2")
        self.assertIn(f"{ORCHESTRATOR} to correct only the faulty evals E2", self.factory("next"))
        self.correct("test 1 = 1")
        self.factory("amend-evals", "--reason", "E2 depended on chance.")
        self.assertIn(f"NEXT: launch {JUDGE}", self.factory("run-evals"))

    def test_a_real_failure_is_not_hidden_behind_a_faulty_eval(self):
        self.built_with("false", code="wrong\n")
        code = self.code()
        self.factory("run-evals")
        self.report("verifier", code, "E2 always exits with 1.")
        self.refused("record", "verifier", "PASS", "--faulty-evals", "E2", because="these evals fail: E1, E3")

    def test_the_user_decides_after_several_corrections(self):
        self.faulty_after_the_verifier()
        state = self.state()
        state["amendments"] = [{"at": "x", "round": 0, "reason": "r"}] * 3
        self.run_file("state.json", state)
        self.assertIn("ask whether", self.factory("next"))

    def test_the_option_fits_only_two_verdicts(self):
        for who, verdict in (("verifier", "FAIL"), ("judge", "PASS"), ("design-review", "PASS")):
            self.assertEqual(2, self.sh("python3", ".factory/factory.py", "record", who, verdict, "--faulty-evals", "E1", ok=False).returncode)

    def test_changes_are_shown_only_after_a_correction(self):
        self.built_with("true")
        self.assertIn("not corrected", self.factory("eval-changes"))
        self.assertFalse(self.allowed("Bash", agent="factory-worker", command="cat .factory/runs/*/evals-history/1/evals.json"))


class PlanSize(FactoryTest):
    """A plan tests enough, gives no worker too much, and says how much runs at the same time."""

    def begin(self, criteria):
        self.start()
        self.names = [f"AC{number}" for number in range(1, criteria + 1)]
        self.run_file("requirements.md", "".join(f"- {name}: x\n" for name in self.names))
        self.factory("checks", "--baseline")
        self.approve()

    def write_plan(self, evals, *tasks):
        self.run_file("plan.json", {"tasks": [{"title": "t", "goal": "g", "files": [f"src/{task['id']}.txt"], "done_when": "d", **task} for task in tasks]})
        self.run_file("evals.json", {"evals": [{"id": f"E{number}", "category": ("correctness", "edge_case", "end_to_end")[number % 3],
                                                "covers": self.names, "run": "false"} for number in range(evals)]})

    def test_one_eval_for_every_two_criteria(self):
        self.begin(9)
        self.write_plan(4, {"id": "T1", "covers": self.names})
        self.refused("plan-ok", because="4 evals are too few for 9 criteria; write at least 5")
        self.write_plan(5, {"id": "T1", "covers": self.names})
        self.factory("plan-ok")

    def test_a_large_task_needs_a_reason(self):
        self.begin(11)
        self.write_plan(6, {"id": "T1", "covers": self.names})
        self.refused("plan-ok", because="task T1 covers 11 criteria, more than 10. Split it")
        self.write_plan(6, {"id": "T1", "covers": self.names, "why_large": " "})
        self.refused("plan-ok", because="Split it")
        self.write_plan(6, {"id": "T1", "covers": self.names, "why_large": "Eleven lines in one file."})
        self.factory("plan-ok")

    def test_a_repair_is_not_held_up_by_what_is_finished(self):
        self.begin(2)
        self.write_plan(3, {"id": "T1", "covers": self.names})
        self.factory("plan-ok")
        self.write("src/T1.txt", "x\n")
        self.factory("task-done", "T1")
        self.factory("rework", "--reason", "x")
        plan = json.loads((self.run_dir / "plan.json").read_text())
        plan["tasks"][0]["covers"] = [f"AC{number}" for number in range(1, 13)]
        plan["tasks"].append({**plan["tasks"][0], "id": "R1", "covers": ["AC1"]})
        self.run_file("plan.json", plan)
        self.factory("plan-ok")

    def test_the_plan_shows_what_runs_at_the_same_time(self):
        self.begin(2)
        self.write_plan(3, {"id": "A", "covers": self.names}, *({"id": name, "depends_on": ["A"]} for name in "BCDE"), {"id": "F", "depends_on": ["B", "E"]})
        self.assertIn("Tasks at the same time, wave by wave: 1, 3, 1, 1", self.factory("plan-ok"))


class Moving(FactoryTest):
    def test_the_restart_job_is_part_of_the_first_step_after_approval(self):
        self.start()
        self.factory("checks", "--baseline")
        self.assertNotIn("CronCreate", self.factory("next"))
        self.assertNotIn("hourly job", self.factory("resume", "--session", "early"))
        self.factory("resume", "--session", "session-under-test")
        self.design()
        note = self.answer_design().stdout
        self.assertIn("NEXT: first, unless this session has done it already, if you have the `CronCreate` tool", note)
        self.assertIn("Then launch factory-orchestrator to write", note)
        self.assertIn("The hourly job of the earlier session doesn't work here", self.factory("resume", "--session", "new"))
        self.plan()
        self.assertNotIn("CronCreate", self.factory("plan-ok"))

    def test_the_earlier_session_is_told_to_stop(self):
        self.start()
        self.assertNotIn("moved", self.factory("resume", "--session", "session-under-test"))
        self.assertIn("The run moved here. Tell the user to archive the earlier session", self.factory("resume", "--session", "new"))
        self.assertIn("goes on in another session", self.hook("prompt", prompt="An agent reported.").stdout)
        self.assertEqual("", self.hook("prompt", session="unrelated", prompt="hi").stdout)
        self.assertIn("NEXT:", self.hook("prompt", session="new", prompt="hi").stdout)
        self.factory("resume", "--session", "session-under-test")
        self.assertIn("NEXT:", self.hook("prompt", prompt="hi").stdout, "it can come back")


if __name__ == "__main__":
    unittest.main()
