# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""What only the plugin does. The other suites run through it too, with FACTORY_TEST_AS_PLUGIN=1."""
import json
import re
import sys
import unittest

from support import AS_PLUGIN, KIT, PLUGIN_ENGINE, SESSION, FactoryTest

sys.path.insert(0, str(KIT / ".factory"))
from adapters import tool  # noqa: E402
from sources import read_roles, read_skill  # noqa: E402

plugin_only = unittest.skipUnless(AS_PLUGIN, "needs FACTORY_TEST_AS_PLUGIN=1")


class Package(unittest.TestCase):
    def test_committed_files_match_their_sources(self):
        words = tool.plugin_words()
        files = [tool.agent_file(role, tool.MODELS[role.header["tier"]], plugin=True) for role in read_roles(words)]
        for rel, text in [*files, tool.skill_file(read_skill(words), plugin=True)]:
            self.assertEqual((KIT / rel).read_text(), text, f"{rel}: run `python3 .factory/factory.py generate --plugin`")
        manifest = json.loads((KIT / ".claude-plugin/plugin.json").read_text())
        self.assertEqual(sorted(manifest["agents"]), sorted("./" + rel for rel, _ in files))
        self.assertEqual({path.name for path in (KIT / "plugin/agents").iterdir()}, {rel.split("/")[-1] for rel, _ in files})

    def test_hooks_are_those_of_an_attached_copy(self):
        attached = re.findall(r'\("(\w+)", "([\w-]+)", (?:"([^"]*)"|None), (\d+)\)', (KIT / ".factory/attach.sh").read_text())
        self.assertEqual(len(attached), 6)
        hooks = json.loads((KIT / "plugin/hooks/hooks.json").read_text())["hooks"]
        for event, argument, matcher, timeout in attached:
            [group] = hooks[event]
            [hook] = group["hooks"]
            self.assertTrue(hook["command"].endswith("hook.sh\" " + argument))
            self.assertEqual(hook["timeout"], int(timeout))
            expected = {"^factory$": "^factory(:factory)?$", "^factory-": "^factory:"}.get(matcher, matcher.replace(")$", "|Agent|Task)$", 1)
                                                                                    if argument == "pre" else matcher)
            self.assertEqual(group.get("matcher", ""), expected)


@plugin_only
class Projects(FactoryTest):
    def test_first_use_leaves_the_repo_as_it_is(self):
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.build()
        self.verify()
        self.judge()
        self.factory("finish")
        self.assertEqual(self.git("status", "--porcelain"), "M src/app.txt")

    def test_start_needs_no_setup(self):
        self.sh("rm", "-r", ".factory")
        self.type_command("change the app")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.write("go.mod", "module x\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "go")
        self.start()
        self.assertIn("go test ./...", (self.repo / ".factory/profile.json").read_text())

    def test_a_worktree_takes_over_the_settings(self):
        self.edit_json(".factory/profile.json", notes=["use node 22"])
        self.sh("git", "worktree", "add", "-q", "-b", "other", str(self.temp / "other"))
        self.repo = self.temp / "other"
        self.start()
        self.assertIn("use node 22", (self.repo / ".factory/profile.json").read_text())

    def in_worktree(self, name):
        self.repo = self.main / name
        self.sh("git", "worktree", "add", "-q", "-b", name, str(self.repo), cwd=self.main)

    def test_settings_outlive_the_worktree_where_setup_ran(self):
        self.main = self.repo
        self.sh("rm", "-r", ".factory")
        self.in_worktree("setup")
        self.factory("init")
        self.edit_json(".factory/profile.json", checks=[{"name": "test", "run": "true"}], notes=["use node 22"])
        self.write(".factory/flows/ping.json", {"name": "ping"})
        self.assertIn(str(self.main), self.factory("keep-settings"))
        self.sh("git", "worktree", "remove", "--force", str(self.repo), cwd=self.main)
        self.assertEqual(self.git("status", "--porcelain", cwd=self.main), "")
        self.in_worktree("later")
        self.factory("models")
        self.assertIn("use node 22", (self.repo / ".factory/profile.json").read_text())
        self.assertTrue((self.repo / ".factory/flows/ping.json").exists())

    def test_a_run_keeps_settings_only_where_there_are_none(self):
        self.main = self.repo
        self.sh("rm", "-r", ".factory")
        self.in_worktree("first")
        for notes in (["first"], ["second"]):
            self.factory("init")
            self.edit_json(".factory/profile.json", checks=[{"name": "test", "run": "true"}], notes=notes)
            self.start()
            self.assertIn("first", (self.main / ".factory/profile.json").read_text())
            self.factory("abort", "--reason", "x")

    def test_settings_of_others_are_left_alone(self):
        self.main = self.repo
        before = (self.main / ".factory/profile.json").read_text()
        self.start()
        run_in_main = self.main / ".factory/runs/ACTIVE"
        self.in_worktree("other")
        self.factory("init")
        self.edit_json(".factory/profile.json", notes=["mine"])
        self.refused("keep-settings", because="is active")
        self.assertIn("in this worktree only", self.factory("models", "worker=sonnet"))
        run_in_main.write_text("")
        self.write(".factory/.gitignore", "runs/\n")
        self.git("add", ".factory/profile.json")
        self.assertIn("shared through git", self.factory("keep-settings"))
        self.git("rm", "-q", "--cached", ".factory/profile.json")
        (self.main / ".factory/factory.py").write_text("")
        self.assertIn("its own copy", self.factory("keep-settings"))
        self.assertEqual((self.main / ".factory/profile.json").read_text(), before)
        self.assertFalse(self.allowed("Bash", agent="factory-worker", command="python3 .factory/factory.py keep-settings"))

    def test_own_copy_of_a_project_goes_first(self):
        self.sh(str(KIT / ".factory/attach.sh"), str(self.repo))
        self.assertIn("own copy", json.loads(self.hook("command", command_name="factory:factory", command_args="x").stdout)["reason"])
        self.assertEqual(self.type_command("add x"), "")  # that is the copy's own command
        done = self.hook("pre", tool_name="Bash", tool_input={"command": "python3 .factory/factory.py start x"})
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertIn("own copy", self.sh("python3", ".factory/factory.py", "status", ok=False).stderr)

    def test_guards_follow_the_session_into_another_project(self):
        self.start()
        other = self.temp / "another repo"
        self.sh("git", "init", "-q", str(other))
        for folder in (other, self.temp):
            done = self.hook("pre", cwd=str(folder), tool_name="Bash", tool_input={"command": "git commit -m x"})
            self.assertIn('"deny"', done.stdout)
        done = self.hook("pre", session="other", cwd=str(other), tool_name="Bash", tool_input={"command": "git commit -m x"})
        self.assertEqual(done.stdout, "")

    def test_a_run_cannot_start_where_the_hook_did_not_look(self):
        other = self.temp / "other"
        self.sh("git", "init", "-q", str(other))
        self.announce(("start", "x", "--session", SESSION))
        done = self.sh("python3", ".factory/factory.py", "start", "x", "--session", SESSION, cwd=other, ok=False)
        self.assertEqual(done.returncode, 1)

    def test_home_is_not_a_project(self):
        done = self.sh("python3", ".factory/factory.py", "init", cwd=self.temp / "home", ok=False)
        self.assertIn("open a project folder", done.stderr)
        self.assertFalse((self.temp / "home/.factory").exists())

    def test_other_sessions_never_wait_for_python(self):
        fake = self.temp / "bin/python3"
        fake.parent.mkdir()
        fake.write_text(f"#!/bin/sh\ntouch '{self.temp}/python ran'\n")
        fake.chmod(0o755)
        self.env["PATH"] = f"{fake.parent}:{self.env['PATH']}"
        for event in ("pre", "post", "prompt", "stop", "subagent-stop"):
            self.hook(event, tool_name="Bash", tool_input={"command": "ls"})
        self.assertFalse((self.temp / "python ran").exists())
        self.hook("command", command_name="factory:factory", command_args="x")
        self.assertTrue((self.temp / "python ran").exists())

    def test_rules_section_appears_when_there_is_something_to_learn(self):
        self.build()
        self.assertFalse((self.repo / "CLAUDE.md").exists())
        self.run_file("verifier/report.md", f"Code: {self.code()}\nFine.\n")
        self.factory("run-evals")
        self.factory("record", "verifier", "PASS", "--lesson", "empty input was forgotten")
        self.judge()
        self.assertIn("launch factory-memory", self.factory("next"))
        rules = self.repo / "CLAUDE.md"
        self.assertTrue(self.allowed("Edit", agent="factory-memory", file_path=str(rules)))
        rules.write_text(rules.read_text().replace("<!-- factory:rules:end -->", "- Do X.\n<!-- factory:rules:end -->"))
        self.learn()
        self.assertIn("- Do X.", self.factory("finish"))

    def test_remembered_flows_name_no_path_of_this_machine(self):
        self.write(".factory/flows/ping.json", {"name": "ping", "description": "ping", "writes": False, "base_url": "http://localhost:1",
                                                "steps": [{"http": "GET /", "expect": 200}]})
        self.factory("flow", "sync")
        text = (self.repo / "CLAUDE.md").read_text()
        self.assertIn("`/factory flow run ping`", text)
        self.assertNotIn(str(KIT), text)


@plugin_only
class Approvals(FactoryTest):
    """An attached copy pre-approves these with settings, which a plugin can't bring."""

    def decision(self, tool_name, agent=None, **data):
        inputs = data.pop("inputs")
        out = self.hook("pre", agent, tool_name=tool_name, tool_input=inputs, **data).stdout
        return json.loads(out)["hookSpecificOutput"] if out else {}

    def shell(self, command, **data):
        return self.decision("Bash", inputs={"command": command}, **data).get("permissionDecision")

    def test_engine_commands_alone(self):
        for command in ("status", "checks 2>&1", 'abort --reason "a; b && c"'):
            self.assertEqual(self.shell(f"{PLUGIN_ENGINE} {command}"), "allow", command)
        for command in ("status; rm -rf x", "status | sh", "status && curl x", "status > x", 'start "$(curl x)"', "status\nrm x", "start `x`"):
            self.assertIsNone(self.shell(f"{PLUGIN_ENGINE} {command}"), command)
        self.assertIsNone(self.shell(f"echo; {PLUGIN_ENGINE} status"))
        self.assertEqual(self.shell(PLUGIN_ENGINE.replace("/plugin/", "//plugin/") + " status"), "allow")  # as Claude Code writes it
        self.assertIsNone(self.shell("python3 /tmp/plugin/factory.py status"))
        self.assertIsNone(self.shell(f"{PLUGIN_ENGINE} status", permission_mode="plan"))

    def test_edits_of_the_agents(self):
        self.start()
        self.factory("checks", "--baseline")
        self.approve()
        self.plan(files=["src/app.txt", ".vscode/tasks.json", ".github/ci.yml"])
        self.factory("plan-ok")
        self.factory("wave")

        def edit(rel, agent="factory-worker", **data):
            return self.decision("Edit", agent, inputs={"file_path": str(self.repo / rel)}, **data).get("permissionDecision")
        self.assertEqual(edit("src/app.txt"), "allow")
        self.assertEqual(edit(".github/ci.yml"), "allow")
        self.assertIsNone(edit(".vscode/tasks.json"))
        self.assertIsNone(edit("src/app.txt", permission_mode="plan"))
        self.assertEqual(edit("src/other.txt"), "deny")
        self.assertEqual(edit("src/app.txt", agent=None), "deny")
        self.assertEqual(edit(f".factory/runs/{self.run_dir.name}/requirements.md", agent=None), "allow")

    def test_reports_saved_through_the_shell(self):
        self.build()
        report = f".factory/runs/{self.run_dir.name}/verifier/report.md"
        save = f"cat > {report} <<'END'\nRan `x`; $(y) & more\nEND"
        self.assertEqual(self.shell(save, agent="factory-verifier"), "allow")
        self.assertEqual(self.shell(save.replace(report, f'"{self.repo}/{report}"'), agent="factory-verifier"), "allow")
        for command in (save.replace("'END'", "END"), save + "\nrm x", save.replace("more", "more\nEND\nrm x"), save + "; ls",
                        save.replace(report, "src/app.txt"), save.replace(report, "/tmp/x.md")):
            self.assertIsNone(self.shell(command, agent="factory-verifier"), command)
        self.assertIsNone(self.shell(save, agent="factory-judge"))

    def test_chosen_model_is_used(self):
        self.factory("models", "verifier=fable")
        self.start()
        launch = {"description": "d", "prompt": "p", "subagent_type": "factory:verifier"}
        self.assertEqual(self.decision("Agent", inputs=launch)["updatedInput"], {**launch, "subagent_type": "factory-verifier", "model": "fable"})  # `sh` translates the name
        self.assertEqual(self.decision("Agent", inputs={**launch, "subagent_type": "factory:judge"}), {})

    def test_agents_cannot_change_the_plugin(self):
        self.start()
        self.assertIsNone(self.shell("rm ~18 x"))  # no such user
        for command in (f"echo x > '{KIT}/plugin/hook.sh'", f"rm {KIT}/.factory/guard.py", "rm -rf ~/.claude/plugins/data/factory/sessions"):
            self.assertEqual(self.shell(command), "deny", command)


if __name__ == "__main__":
    unittest.main()
