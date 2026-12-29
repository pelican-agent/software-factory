# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""A run in a worktree is guarded there, also when Claude Code runs the hooks from the main folder."""
import json
import shutil
import unittest

from support import SESSION, FactoryTest


class WorktreeSession(FactoryTest):
    """The desktop app: the session works in a worktree, and its hooks are those of the main folder."""

    def setUp(self):
        super().setUp()
        self.git("add", "-A")
        self.git("commit", "-qm", "attach the factory", "--allow-empty")  # the plugin adds nothing to the repo
        self.main = self.repo
        self.repo = self.main / ".claude/worktrees/feature"
        self.sh("git", "-C", str(self.main), "worktree", "add", "-q", "-b", "feature", str(self.repo), cwd=self.main)

    def hook(self, event, agent=None, session=SESSION, cwd=None, **data):
        data = {"session_id": session, "cwd": str(cwd or self.repo), **data}
        if agent:
            data.update(agent_id="agent-1", agent_type=agent)
        return self.sh("python3", ".factory/factory.py", "hook", event, stdin=json.dumps(data), ok=False, cwd=self.main)

    def test_whole_run_with_commit(self):
        self.type_command("--commit change the app")
        self.build()
        self.assertEqual(self.state()["mode"], "commit")
        self.assertIn("Committed to `factory/change-app`", self.finish())
        self.assertEqual(self.git("branch", "--show-current"), "factory/change-app")
        self.assertEqual(self.sh("git", "branch", "--show-current", cwd=self.main).stdout.strip(), "main")
        self.assertFalse((self.main / ".factory/runs/ACTIVE").exists())

    def test_guards_apply(self):
        self.start()
        self.assertFalse(self.allowed("Bash", command="git commit -m x"))
        self.assertFalse(self.allowed("Write", agent="factory-worker", file_path=str(self.repo / "src/other.txt")))
        self.assertFalse(self.allowed("Write", agent="factory-worker", file_path=str(self.main / "src/other.txt")))
        self.assertIn("block", self.hook("stop").stdout)

    def test_guards_follow_the_session_into_other_folders(self):
        self.start()
        for folder in (self.repo / "src", self.main, self.temp):
            with self.subTest(folder):
                done = self.hook("pre", cwd=folder, tool_name="Bash", tool_input={"command": "git commit -m x"})
                self.assertIn('"deny"', done.stdout)

    def test_choice_typed_in_a_subfolder_counts(self):
        self.hook("command", cwd=self.repo / "src", command_name="factory", command_args="--commit x")
        self.start()
        self.assertEqual(self.state()["mode"], "commit")

    def test_sessions_elsewhere_are_left_alone(self):
        self.start()
        self.assertTrue(self.allowed("Bash", session="in-main", command="git commit -m x"))
        done = self.hook("pre", session="in-main", cwd=self.main, tool_name="Bash", tool_input={"command": "git commit -m x"})
        self.assertEqual(done.stdout, "")

    def test_run_in_main_is_not_confused_with_one_in_a_worktree(self):
        self.start()
        worktree, self.repo = self.repo, self.main
        self.sh("python3", ".factory/factory.py", "hook", "pre", stdin=json.dumps({
            "session_id": "in-main", "cwd": str(self.main), "tool_name": "Bash",
            "tool_input": {"command": "python3 .factory/factory.py start x"}}))
        self.sh("python3", ".factory/factory.py", "start", "Main run", "--session", "in-main")
        self.assertIn("Main run", (self.run_dir / "state.json").read_text())
        done = self.hook("pre", session="in-main", cwd=worktree, tool_name="Bash", tool_input={"command": "git commit -m x"})
        self.assertIn('"deny"', done.stdout)

    def test_damaged_run_still_blocks_only_its_session(self):
        self.start()
        self.run_file("state.json", "{")
        self.assertFalse(self.allowed("Bash", command="ls"))
        self.assertTrue(self.allowed("Bash", session="someone-else", command="ls"))

    def test_older_engine_in_the_worktree_does_not_swallow_messages(self):
        self.write(".factory/factory.py", "import sys; print('usage: ...'); sys.exit(2)")
        done = self.hook("prompt", prompt="hello")
        self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_deleted_worktree_does_no_harm(self):
        shutil.rmtree(self.repo)
        done = self.hook("pre", cwd=self.main, tool_name="Bash", tool_input={"command": "ls"})
        self.assertEqual((done.returncode, done.stdout), (0, ""))


class HooksMustBeActive(FactoryTest):
    def start_unseen(self, *args):
        return self.sh("python3", ".factory/factory.py", *args, ok=False)

    def test_start_without_hooks_is_refused(self):
        for args in (["start", "x"], ["start", "x", "--session", SESSION]):
            done = self.start_unseen(*args)
            self.assertEqual(done.returncode, 1)
            self.assertIn("hooks did not see this command", done.stderr)
        self.assertFalse((self.repo / ".factory/runs/ACTIVE").exists())

    def test_a_start_through_a_variable_is_seen(self):
        for command, seen in (('P=".factory/factory.py"; python3 "$P" start "x" --session s', True), ("P=.factory/factory.py\npython3 ${P} resume", True),
                              ('P=".factory/factory.py"; python3 "$P" status', False)):
            proof = self.repo / ".factory/runs/guarded" / f"{SESSION}.json"
            proof.unlink(missing_ok=True)
            self.hook("pre", tool_name="Bash", tool_input={"command": command})
            self.assertEqual(seen, proof.exists(), command)

    def test_proof_is_for_one_session_and_one_start(self):
        self.announce(("start", "x", "--session", "another"))
        self.assertEqual(self.start_unseen("start", "x", "--session", SESSION).returncode, 1)
        self.start()
        self.factory("abort", "--reason", "next")
        self.assertEqual(self.start_unseen("start", "x", "--session", SESSION).returncode, 1)

    def test_resume_in_a_new_session_needs_hooks_too(self):
        self.start()
        self.assertEqual(self.start_unseen("resume", "--session", "new").returncode, 1)
        self.factory("resume", "--session", "new")
        self.factory("resume")
        self.assertFalse(self.allowed("Bash", session="new", command="git commit -m x"))

    def test_agents_cannot_forge_the_proof(self):
        self.assertFalse(self.allowed("Bash", command="mkdir -p .factory/runs/guarded; touch .factory/runs/guarded/s.json"))
        self.assertFalse(self.allowed("Write", file_path=str(self.repo / ".factory/runs/guarded/s.json")))


if __name__ == "__main__":
    unittest.main()
