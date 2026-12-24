# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""A run says what it cost, and doesn't spend tokens where nothing is gained."""
import datetime as dt
import json
import subprocess
import unittest

from support import SESSION, FactoryTest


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
        self.assertIn("| your session | 2 | 200 | 800 | 20,000 | 67% |", out)
        self.assertIn("| judge | 1 | 200 | 800 | 0 | 33% |", out)
        self.assertIn("Together about 6k tokens", out)
        self.assertIn("## Tokens used", self.factory("abort", "--reason", "x"))
        self.assertIn("| judge | 1 |", self.factory("usage"))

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
        self.assertIn("NEXT: launch factory-verifier", self.factory("task-done", "T1"))
        self.assertNotIn("NEXT", self.factory("checks"), "agents run this one, and the next step is not theirs")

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

    def test_nothing_here_can_stop_the_user_from_writing(self):
        """An older engine doesn't know this event, and a hook that fails would swallow the message."""
        command = json.loads((self.repo / ".claude/settings.json").read_text())["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        for engine in ("import sys; sys.exit(2)", "raise SystemExit('broken')", "syntax error("):
            self.write(".factory/factory.py", engine)
            done = subprocess.run(["sh", "-c", command], input="{}", text=True, capture_output=True, cwd=self.repo,
                                  env={**self.env, "CLAUDE_PROJECT_DIR": str(self.repo)})
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), engine)


if __name__ == "__main__":
    unittest.main()
