# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""A run says what it cost, and doesn't spend tokens where nothing is gained."""
import datetime as dt
import json
import subprocess
import unittest

from support import SESSION, FactoryTest, attached_only


def message(number, output=0, new=0, reread=0, minutes=1, model="claude-opus-5-6"):
    at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)
    return {"type": "assistant", "timestamp": at.isoformat().replace("+00:00", "Z"), "message": {
        "id": f"m{number}", "role": "assistant", "model": model, "usage": {
            "input_tokens": 1, "output_tokens": output, "cache_creation_input_tokens": new - 1, "cache_read_input_tokens": reread}}}


class UsageTest(FactoryTest):
    def transcript(self, name, *messages):
        path = self.temp / f"{name}.jsonl"
        path.write_text("\n".join(map(json.dumps, messages)))
        return str(path)

    def start_with_transcript(self, path):
        self.hook("pre", tool_name="Bash", tool_input={"command": "python3 .factory/factory.py start x"}, transcript_path=path)
        self.sh("python3", ".factory/factory.py", "start", "x", "--session", SESSION)

    def agent_stops(self, agent, path, number="1"):
        self.sh("python3", ".factory/factory.py", "hook", "subagent-stop", stdin=json.dumps({
            "session_id": SESSION, "cwd": str(self.repo), "agent_id": number, "agent_type": f"factory-{agent}",
            "stop_hook_active": True, "agent_transcript_path": path}))


class Usage(UsageTest):
    def test_shares_are_counted_from_the_start_of_the_run(self):
        self.start_with_transcript(self.transcript("main", message(1, 9999, 9999, 9999, minutes=-5), message(2, 100, 400, 10_000),
                                                   message(3, 1, 1, 0), message(3, 100, 400, 10_000)))
        self.agent_stops("judge", self.transcript("judge", message(1, 200, 800, 0)))
        out = self.factory("usage")
        self.assertIn("| your session | 2 | 200 | 800 | 20,000 | 60% |", out)
        self.assertIn("| judge | 1 | 200 | 800 | 0 | 40% |", out)
        self.assertIn("Together about 5k tokens", out)
        self.assertIn("## Tokens used", self.factory("abort", "--reason", "x"))
        self.assertIn("| judge | 1 |", self.factory("usage"))

    def test_prices_depend_on_the_model_and_the_cache(self):
        def used(name, model, **usage):
            path = self.transcript(name, {"type": "assistant", "message": {"id": "m", "model": model, "usage": usage}})
            self.agent_stops("judge", path, name)
        self.start_with_transcript(None)
        used("a", "claude-opus-5-6", cache_read_input_tokens=1_000_000)  # 50k
        used("b", "claude-opus-4-8", cache_read_input_tokens=1_000_000)  # 100k
        used("c", "claude-fable-5-2", cache_read_input_tokens=1_000_000)  # 25k
        used("d", "claude-opus-5-6", input_tokens=5_000, cache_creation_input_tokens=60_000, cache_creation={"ephemeral_1h_input_tokens": 20_000})  # 5k + 50k + 40k
        used("e", "claude-opus-5-6", output_tokens=6_000, cache_creation=None)  # 30k
        self.assertIn("Together about 300k tokens", self.factory("usage"))

    def test_an_agent_recorded_by_an_older_engine_still_counts(self):
        self.start_with_transcript(None)
        run = next((self.repo / ".factory/runs").glob("2*"))
        with open(run / "events.jsonl", "a") as log:
            log.write(json.dumps({"at": "x", "event": "agent_done", "agent": "factory-judge", "id": "1", "models": [],
                                  "usage": {"calls": 1, "output": 1000, "new_input": 4000, "reread": 200_000}}) + "\n")
        self.assertIn("Together about 20k tokens", self.factory("usage"))

    def test_agent_that_was_sent_back_counts_once_and_two_launches_twice(self):
        self.start_with_transcript(None)
        self.agent_stops("worker", self.transcript("a", message(1, 10, 10)), "a")
        self.agent_stops("worker", self.transcript("a", message(1, 10, 10), message(2, 10, 10)), "a")
        self.agent_stops("worker", self.transcript("b", message(1, 5, 5)), "b")
        out = self.factory("usage")
        self.assertIn("| worker | 2 | 20 | 20 |", out)
        self.assertIn("| worker | 1 | 5 | 5 |", out)
        self.assertEqual(out.count("| worker |"), 2)

    def test_what_is_not_known_is_said(self):
        self.start_with_transcript("/nowhere")
        self.assertIn("nothing is known", self.factory("usage"))
        self.agent_stops("judge", self.transcript("judge", message(1, 200, 800)))
        self.agent_stops("memory", "/nowhere", "2")
        self.assertIn("Not counted, because Claude Code didn't say: your session, memory.", self.factory("usage"))

    def test_a_run_continued_in_another_session_counts_both(self):
        self.start_with_transcript(self.transcript("one", message(1, 10, 10)))
        two = self.transcript("two", message(1, 10, 10))
        self.hook("pre", session="new", tool_name="Bash", tool_input={"command": "python3 .factory/factory.py resume"}, transcript_path=two)
        self.sh("python3", ".factory/factory.py", "resume", "--session", "new")
        self.assertIn("| your session | 2 | 20 | 20 |", self.factory("usage"))

    def test_without_any_run(self):
        self.refused("usage", because="no factory runs yet")


class Cost(UsageTest):
    """The user sees the cost where they decide something, and hears when a new session would be cheaper."""

    def begin(self, *messages):
        self.start_with_transcript(self.transcript("main", *messages))
        self.run_file("requirements.md", "- AC1: a\n- AC2: b\n")

    def test_the_page_says_what_was_used(self):
        self.begin(message(1, 1000, 4000, 0))
        self.assertNotIn("new session", self.factory("checks", "--baseline"))
        self.agent_stops("orchestrator", self.transcript("o1", message(1, 2000, 8000)), "1")
        self.agent_stops("orchestrator", self.transcript("o2", message(1, 1000, 4000)), "2")
        self.design()
        page = self.factory("design")
        self.assertIn("## Cost so far\n\nUsed so far: about 40k tokens, counted as plain input (orchestrator 75%, your session 25%).\n", page)
        self.assertNotIn("new session", page)

    def test_nothing_is_said_when_nothing_is_known(self):
        self.begin()
        self.factory("checks", "--baseline")
        self.design()
        self.assertNotIn("Cost so far", self.factory("design"))

    def test_a_full_session_is_named_where_the_run_can_move(self):
        self.begin(message(1, 10, 1000, 10_000), message(2, 10, 1000, 226_000))
        told = "This session holds about 227k tokens, and every further step reads them again. To save them, type `/factory resume` in a new session"
        self.assertIn("Tell the user in one line, then go on: " + told, self.factory("checks", "--baseline"))
        self.design()
        self.assertIn(told, self.factory("design"))
        self.hook("pre", session="new", tool_name="Bash", tool_input={"command": "python3 .factory/factory.py resume"},
                  transcript_path=self.transcript("two", message(1, 10, 1000)))
        self.sh("python3", ".factory/factory.py", "resume", "--session", "new")
        self.assertNotIn("new session", self.factory("design"))

    def test_a_full_session_is_named_before_a_run_starts(self):
        def typed(text, *messages):
            return self.hook("command", command_name="factory", command_args=text, transcript_path=self.transcript("t", *messages)).stdout
        full = message(1, 10, 1000, 200_000)
        self.assertIn("ask whether to go on here", typed("add a flag", full))
        self.assertIn("chose mode `commit`", typed("--commit add a flag", full))
        self.assertNotIn("ask whether", typed("add a flag", message(1, 10, 1000, 100_000)))
        self.assertNotIn("ask whether", typed("status", full))
        self.assertNotIn("ask whether", self.hook("command", command_name="factory", command_args="add a flag").stdout)


class ProgressChannel(FactoryTest):
    POST = "mcp__chat__post_message"

    def test_only_the_named_tools_may_write_and_only_from_the_main_session(self):
        self.edit_json(".factory/profile.json", progress_tools=[self.POST])
        self.assertIn(f"Progress may be posted with: {self.POST}", self.start())
        self.assertTrue(self.allowed(self.POST, text="Slice 1 works."))
        self.assertFalse(self.allowed(self.POST, agent="factory-worker", text="x"))
        self.assertFalse(self.allowed(self.POST, agent="general-purpose", text="x"))
        self.assertFalse(self.allowed(self.POST, text="DELETE FROM users"))
        for tool in ("mcp__chat__delete_message", "mcp__other__post_message", "mcp__chat__post_message_all"):
            self.assertFalse(self.allowed(tool, text="x"), tool)

    def test_nothing_may_be_posted_unless_the_user_named_it(self):
        self.assertNotIn("Progress may be posted", self.start())
        self.assertFalse(self.allowed(self.POST, text="x"))

    def test_naming_a_tool_during_a_run_changes_nothing(self):
        self.start()
        self.edit_json(".factory/profile.json", progress_tools=[self.POST])
        self.assertFalse(self.allowed(self.POST, text="x"))
        self.refused("checks", "--baseline", because="profile.json changed during the run")

    def test_wrong_settings_are_refused(self):
        for names, because in (("mcp__chat__post", "must be a list"), (["post_message"], "must be a list"), ([1], "must be a list"), (["mcp__chat__*"], "must be a list"),
                               ([self.POST, "mcp__mail__send"], "more than one service")):
            self.edit_json(".factory/profile.json", progress_tools=names)
            self.refused("start", "x", because=because)
        self.edit_json(".factory/profile.json", progress_tools=[self.POST, "mcp__chat__update_checklist"])
        self.start()


class NextStepComesAlong(FactoryTest):
    """Every call of the main session reads its whole conversation again, so it shouldn't have to ask what is next."""

    def turn(self, prompt="<agent report>", session=SESSION, **data):
        return self.hook("prompt", session=session, prompt=prompt, **data).stdout

    def test_with_each_new_turn_of_the_runs_session(self):
        self.assertEqual(self.turn(), "")
        self.start()
        self.assertIn("NEXT: run `python3 .factory/factory.py checks --baseline`", self.turn())
        self.assertEqual(self.turn(session="another"), "")
        self.assertEqual(self.turn("/factory approve"), "", "the command's own hook answers this")
        self.assertEqual(self.hook("prompt", agent="factory-worker", prompt="x").stdout, "")

    def test_with_every_step_of_a_run(self):
        self.start()
        self.assertIn("NEXT: launch factory-orchestrator", self.factory("checks", "--baseline"))
        self.design()
        self.assertIn("NEXT: launch factory-orchestrator to write", self.answer_design().stdout)
        self.plan()
        self.factory("plan-ok")
        self.assertIn("NEXT: launch one factory-worker", self.turn())
        self.assertIn("T1: app  (owns src/app.txt)", self.turn())
        self.write("src/app.txt", "new\n")
        self.assertIn("NEXT: run `python3 .factory/factory.py checks`", self.factory("task-done", "T1"))
        self.assertIn("NEXT: run `python3 .factory/factory.py run-evals`", self.factory("checks"))
        self.assertIn("NEXT: launch factory-verifier", self.factory("run-evals"))
        self.assertNotIn("NEXT", self.factory("results"), "agents run this one, and the next step is not theirs")

    def test_next_wave_starts_by_itself(self):
        self.start()
        self.factory("checks", "--baseline")
        self.approve()
        self.plan()
        tasks = json.loads((self.run_dir / "plan.json").read_text())["tasks"]
        self.run_file("plan.json", {"tasks": tasks + [{**tasks[0], "id": "T2", "files": ["docs/a.md"], "depends_on": ["T1"]}]})
        self.factory("plan-ok")
        self.assertEqual(self.state()["tasks"], {"T1": "in_progress"})
        out = self.factory("task-done", "T1")
        self.assertIn("T2: app  (owns docs/a.md)", out)
        self.assertNotIn("T1: app", out)
        self.assertEqual(self.factory("wave"), out)

    @attached_only
    def test_nothing_here_can_stop_the_user_from_writing(self):
        """An older engine doesn't know this event, and a hook that fails would swallow the message."""
        command = json.loads((self.repo / ".claude/settings.json").read_text())["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        for engine in ("import sys; sys.exit(2)", "raise SystemExit('broken')", "syntax error("):
            self.write(".factory/factory.py", engine)
            done = subprocess.run(["sh", "-c", command], input="{}", text=True, capture_output=True, cwd=self.repo,
                                  env={**self.env, "CLAUDE_PROJECT_DIR": str(self.repo)})
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), engine)


class LearningOnlyWhenThereIsSomething(FactoryTest):
    def test_clean_run_needs_no_memory_agent(self):
        self.build()
        self.verify()
        self.judge()
        self.assertIn("NEXT: run `python3 .factory/factory.py finish`", self.factory("next"))
        self.assertIn("Nothing went wrong, so there was nothing to learn from.", self.factory("finish"))

    def test_stopped_run_does_not_claim_that_nothing_went_wrong(self):
        self.build()
        self.assertNotIn("Nothing went wrong", self.factory("abort", "--reason", "user asked"))

    def needs_memory(self, because):
        self.assertIn(f"launch factory-memory; there was {because}", self.factory("next"))
        self.refused("finish", because="factory-memory has not run")
        self.learn()
        self.assertIn("## Rules added to CLAUDE.md\n\nNone\n", self.factory("finish"))

    def test_reported_lesson(self):
        self.build()
        self.run_file("verifier/report.md", f"Code: {self.code()}\n")
        self.factory("run-evals")
        self.factory("record", "verifier", "PASS", "--lesson", "Dates were read as US dates.")
        self.judge()
        self.needs_memory("a lesson an agent reported")
        self.assertTrue(any("US dates" in path.read_text() for path in self.repo.glob(".factory/runs/*/events.jsonl")))

    def test_failed_check_that_was_fixed(self):
        self.edit_json(".factory/profile.json", checks=[{"name": "test", "run": "! grep -q broken src/app.txt"}])
        self.build()
        self.write("src/app.txt", "new, broken\n")
        self.factory("checks")
        self.write("src/app.txt", "new\n")
        self.verify()
        self.judge()
        self.needs_memory("failed checks or evals")

    def test_repair_round(self):
        self.build()
        self.run_file("verifier/report.md", f"Code: {self.code()}\n")
        self.factory("record", "verifier", "FAIL")
        self.factory("rework")
        plan = json.loads((self.run_dir / "plan.json").read_text())["tasks"]
        self.run_file("plan.json", {"tasks": plan + [{**plan[0], "id": "R1-1"}]})
        self.factory("plan-ok")
        self.factory("task-done", "R1-1")
        self.verify()
        self.judge()
        self.needs_memory("repair rounds, a failed verdict")

    def test_revised_design(self):
        self.start()
        self.factory("checks", "--baseline")
        self.design()
        self.approve(reason="The user wanted it simpler.")
        self.plan()
        self.factory("plan-ok")
        self.write("src/app.txt", "new\n")
        self.factory("task-done", "T1")
        self.verify()
        self.judge()
        self.needs_memory("a revised design")


if __name__ == "__main__":
    unittest.main()
