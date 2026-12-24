# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""The user alone decides how far a run goes, and only verified files leave the working tree."""
import json
import unittest

from support import SESSION, FactoryTest


class ChoosingTheMode(FactoryTest):
    def mode_after(self, typed, *options):
        self.type_command(typed)
        self.start(*options)
        mode = self.state()["mode"]
        self.factory("abort", "--reason", "next case")
        return mode

    def test_typed_options(self):
        self.git("remote", "add", "origin", str(self.temp / "nowhere.git"))
        for typed, mode in (("add a flag", "local"), ("--read-only why is it slow", "read-only"), ("--commit add a flag", "commit"),
                            ("--push PROJ-12", "push"), ("PROJ-12 --push", "push"), ("https://x.test/PROJ-12 --commit", "commit"),
                            ("add a --push flag", "local"), ("support --push", "local"), ("PROJ-12 needs --push", "local")):
            with self.subTest(typed):
                self.assertEqual(self.mode_after(typed), mode)

    def test_unclear_options_stop_the_command(self):
        for typed in ("--push --read-only x", "--force x", "PROJ-12 --yolo"):
            with self.subTest(typed):
                self.assertEqual(json.loads(self.type_command(typed))["decision"], "block")

    def test_option_inside_the_request_is_pointed_out(self):
        self.assertIn("read as part of the work", self.type_command("add a flag --push"))

    def test_agents_can_lower_but_not_raise_the_mode(self):
        self.refused("start", "x", "--session", SESSION, "--mode", "push", because="only the user can choose")
        self.type_command("--commit x")
        self.refused("start", "x", "--session", SESSION, "--mode", "push", because="only the user can choose")
        self.refused("start", "x", "--session", "another", "--mode", "commit", because="only the user can choose")
        self.assertEqual(self.mode_after("--commit x", "--mode", "read-only"), "read-only")

    def test_choice_is_used_once(self):
        self.assertEqual(self.mode_after("--commit x"), "commit")
        self.start()
        self.assertEqual(self.state()["mode"], "local")

    def test_agents_cannot_forge_the_choice(self):
        # No run is active yet, which is when the mode is chosen.
        self.assertFalse(self.allowed("Bash", command="echo '{}' | python3 .factory/factory.py hook command"))
        self.assertFalse(self.allowed("Bash", command="echo '{\"mode\":\"push\"}' > .factory/runs/requests/s.json"))
        self.assertFalse(self.allowed("Write", file_path=str(self.repo / ".factory/runs/requests/s.json")))
        self.assertTrue(self.allowed("Bash", command="git push"))

    def test_other_words_after_factory_choose_nothing(self):
        for typed in ("status", "setup", ""):
            self.assertEqual(self.type_command(typed), "")
        self.assertFalse((self.repo / ".factory/runs/requests").exists())


class ReadOnly(FactoryTest):
    def setUp(self):
        super().setUp()
        self.write("src/other.txt", "the user's unfinished work\n")
        self.edit_json(".factory/profile.json", checks=[{"name": "test", "run": "false"}])
        self.type_command("--read-only why does it say old")
        self.start()
        self.factory("checks", "--baseline")

    def report(self):
        code = self.state()["baseline_checks"]["fingerprint"]
        self.run_file("verifier/report.md", f"Code: {code}\nsrc/app.txt:1 says old.\n")

    def test_reports_without_touching_the_repo(self):
        self.assertIn("factory-verifier", self.factory("next"))
        self.report()
        self.factory("record", "verifier", "PASS")
        self.assertIn("Nothing in the repo changed", self.factory("finish"))
        self.assertEqual((self.repo / "src/other.txt").read_text(), "the user's unfinished work\n")

    def test_nothing_can_be_built(self):
        for command in (["design-ok"], ["plan-ok"], ["wave"], ["rework", "--reason", "x"]):
            self.refused(*command, because="read-only")
        for agent in (None, "factory-worker", "factory-verifier"):
            self.assertFalse(self.allowed("Edit", agent=agent, file_path="src/app.txt"))

    def test_a_change_made_through_the_shell_is_caught(self):
        self.report()
        self.factory("record", "verifier", "PASS")
        self.write("src/app.txt", "changed\n")
        self.refused("finish", because="read-only, but the code changed")


class Shipping(FactoryTest):
    def setUp(self):
        super().setUp()
        self.origin = self.temp / "origin.git"
        self.sh("git", "init", "-q", "--bare", str(self.origin))
        self.git("remote", "add", "origin", str(self.origin))
        self.git("push", "-q", "origin", "main")
        self.main = self.git("rev-parse", "main")

    def remote_branches(self):
        return self.git("ls-remote", "--heads", "origin").replace("refs/heads/", "").split()[1::2]

    def git_hook(self, name, script):
        path = self.write(f".git/hooks/{name}", "#!/bin/sh\n" + script)
        path.chmod(0o755)

    def run_in_mode(self, mode):
        self.type_command(f"--{mode} change the app")
        self.build()
        return self.finish()

    def test_commit(self):
        out = self.run_in_mode("commit")
        self.assertIn("Committed to `factory/change-app`", out)
        self.assertEqual(self.git("branch", "--show-current"), "factory/change-app")
        self.assertEqual(self.git("diff", "--name-only", "main", "HEAD"), "src/app.txt")
        self.assertEqual(self.git("rev-parse", "main"), self.main)
        self.assertEqual(self.remote_branches(), ["main"])
        self.assertIn("exactly what that run left", self.factory("status"))

    def test_push(self):
        out = self.run_in_mode("push")
        self.assertIn("Pushed to `origin`", out)
        self.assertEqual(sorted(self.remote_branches()), ["factory/change-app", "main"])
        self.assertEqual(self.git("ls-remote", "origin", "main").split()[0], self.main)

    def test_existing_branches_are_never_reused(self):
        self.git("branch", "factory/change-app")
        self.assertIn("`factory/change-app-2`", self.run_in_mode("push"))

    def test_new_and_deleted_files_are_committed(self):
        self.type_command("--commit x")
        self.start()
        self.factory("checks", "--baseline")
        self.approve()
        self.plan(files=["src/**"])
        self.factory("plan-ok")
        self.factory("wave")
        self.write("src/app.txt", "new\n")
        self.write("src/a [1].txt", "odd name\n")
        (self.repo / "src/other.txt").unlink()
        self.factory("task-done", "T1")
        self.finish()
        self.assertEqual(self.git("ls-tree", "--name-only", "HEAD", "src/"), "src/a [1].txt\nsrc/app.txt")

    def test_default_run_commits_nothing(self):
        self.build()
        self.assertIn("nothing committed or pushed", self.finish())
        self.assertEqual(self.git("rev-parse", "HEAD"), self.main)
        self.assertEqual(self.git("branch", "--format=%(refname:short)"), "main")

    def test_dirty_tree_is_refused(self):
        self.write("src/other.txt", "mine\n")
        self.type_command("--commit x")
        self.refused("start", "x", "--session", SESSION, "--allow-dirty", because="clean working tree")

    def test_push_without_a_remote_is_refused_before_any_work(self):
        self.git("remote", "remove", "origin")
        self.type_command("--push x")
        self.refused("start", "x", "--session", SESSION, because="needs a git remote")

    def test_failing_commit_hook_leaves_the_work_in_place(self):
        self.git_hook("pre-commit", "echo no ticket number >&2; exit 1\n")
        out = self.run_in_mode("push")
        self.assertIn("**Not committed.**", out)
        self.assertIn("no ticket number", out)
        self.assertEqual(self.git("branch", "--show-current"), "main")
        self.assertEqual(self.git("branch", "--list", "factory/*"), "")
        self.assertEqual((self.repo / "src/app.txt").read_text(), "new\n")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")

    def test_code_changed_by_a_commit_hook_is_not_pushed(self):
        self.git_hook("pre-commit", "echo reformatted > src/app.txt; git add src/app.txt\n")
        self.assertIn("**Not pushed.** A commit hook changed the code", self.run_in_mode("push"))
        self.assertEqual(self.remote_branches(), ["main"])

    def test_rejected_push_keeps_the_commit(self):
        hook = self.origin / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho protected; exit 1\n")
        hook.chmod(0o755)
        out = self.run_in_mode("push")
        self.assertIn("**Not pushed.** To try again", out)
        self.assertEqual(self.git("branch", "--show-current"), "factory/change-app")

    def test_stopped_run_ships_nothing(self):
        self.type_command("--push x")
        self.build()
        self.factory("abort", "--reason", "user asked")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.main)
        self.assertEqual(self.remote_branches(), ["main"])


if __name__ == "__main__":
    unittest.main()
