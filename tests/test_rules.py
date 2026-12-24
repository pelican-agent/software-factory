# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Learned rules live in the instruction file the project already uses, and moving them loses nothing."""
import json
import unittest

from support import KIT, FactoryTest, attached_only

RULE = "- Validate input, because empty names crash. (2026-12-24)"


class RulesTest(FactoryTest):
    def read(self, rel):
        return (self.repo / rel).read_text()

    def learn_rule(self, rel, text=RULE):
        self.write(rel, self.read(rel).replace("<!-- factory:rules:end -->", text + "\n<!-- factory:rules:end -->"))

    def setting(self):
        return json.loads(self.read(".factory/profile.json")).get("rules_file")


@attached_only
class Attaching(RulesTest):
    def attach(self, **files):
        self.repo = self.temp / "fresh"
        self.repo.mkdir()
        for name, text in files.items():
            self.write(f"{name}.md", text)
        self.git("init", "-q")
        self.sh(str(KIT / ".factory/attach.sh"), str(self.repo))

    def test_claude_md_is_the_default(self):
        self.attach()
        self.assertIsNone(self.setting())
        self.assertIn("factory:rules:start", self.read("CLAUDE.md"))
        self.assertFalse((self.repo / "AGENTS.md").exists())

    def test_project_with_only_agents_md_keeps_using_it(self):
        """A new CLAUDE.md without the import would make Claude Code stop reading the project's AGENTS.md."""
        self.attach(AGENTS="# Our rules\n\nUse tabs.\n")
        self.assertEqual(self.setting(), "AGENTS.md")
        self.assertEqual(self.read("CLAUDE.md"), "@AGENTS.md\n")
        self.assertTrue(self.read("AGENTS.md").startswith("# Our rules\n\nUse tabs.\n\n## Engineering rules"))
        self.assertIn("the learned rules in `AGENTS.md`", self.read(".claude/agents/factory-memory.md"))
        before = self.read("AGENTS.md"), self.read("CLAUDE.md")
        self.sh(str(KIT / ".factory/attach.sh"), str(self.repo))
        self.assertEqual((self.read("AGENTS.md"), self.read("CLAUDE.md")), before)

    def test_project_with_both_files_is_not_changed_silently(self):
        self.attach(AGENTS="shared\n", CLAUDE="ours\n")
        self.assertIsNone(self.setting())
        self.assertEqual(self.read("AGENTS.md"), "shared\n")

    def test_claude_md_that_links_to_agents_md(self):
        self.repo = self.temp / "fresh"
        self.write("AGENTS.md", "shared\n")
        (self.repo / "CLAUDE.md").symlink_to("AGENTS.md")
        self.git("init", "-q")
        self.sh(str(KIT / ".factory/attach.sh"), str(self.repo))
        self.assertEqual(self.setting(), "AGENTS.md")
        self.assertTrue((self.repo / "CLAUDE.md").is_symlink())
        self.assertNotIn("@AGENTS.md", self.read("AGENTS.md"))


@attached_only
class Moving(RulesTest):
    def move(self, name="AGENTS.md"):
        return self.factory("rules-file", name)

    def test_there_and_back(self):
        self.write("CLAUDE.md", "# Ours\n\nUse tabs.\n\n" + self.read("CLAUDE.md").split("\n", 2)[2] + "\n## Deploying\n\nAsk Kim.\n")
        self.learn_rule("CLAUDE.md", RULE + "\n  with a second line")
        self.write(".factory/flows/f.json", {"name": "f", "description": "d", "writes": False, "base_url": "http://localhost:1",
                                             "steps": [{"http": "GET /x", "expect": 200}]})
        self.factory("flow", "sync")
        self.assertIn("learned rules are now in AGENTS.md", self.move())
        self.assertEqual(self.read("CLAUDE.md"), "@AGENTS.md\n\n# Ours\n\nUse tabs.\n\n## Deploying\n\nAsk Kim.\n")
        for text in (RULE + "\n  with a second line", "### Personalised tests", "`f`: d"):
            self.assertEqual(self.read("AGENTS.md").count(text), 1, text)
        self.assertIn("`AGENTS.md`", self.read(".claude/agents/factory-memory.md"))
        self.move("CLAUDE.md")
        self.assertEqual(self.read("CLAUDE.md").count(RULE), 1)
        self.assertNotIn("factory:", self.read("AGENTS.md"))
        self.assertIn("Ask Kim.", self.read("CLAUDE.md"))

    def test_rules_already_there_are_merged(self):
        self.learn_rule("CLAUDE.md")
        self.write("AGENTS.md", "<!-- factory:rules:start -->\n- Older rule.\n<!-- factory:rules:end -->\n")
        self.move()
        self.assertIn(f"- Older rule.\n{RULE}\n<!-- factory:rules:end -->", self.read("AGENTS.md"))

    def test_agent_file_edited_by_hand_is_reported_not_replaced(self):
        self.write(".claude/agents/factory-memory.md", "mine\n")
        self.assertIn("factory-memory.md was edited by hand", self.move())
        self.assertEqual(self.read(".claude/agents/factory-memory.md"), "mine\n")

    def test_refusals(self):
        self.refused("rules-file", "README.md", because="CLAUDE.md or AGENTS.md")
        self.write("AGENTS.md", "<!-- factory:rules:end -->\n")
        before = self.read("CLAUDE.md")
        self.refused("rules-file", "AGENTS.md", because="once each")
        self.assertEqual(self.read("CLAUDE.md"), before)
        self.start("--allow-dirty")
        self.refused("rules-file", "AGENTS.md", because="is active")

    def test_setting_cannot_point_anywhere_else(self):
        self.edit_json(".factory/profile.json", rules_file="src/app.txt")
        self.refused("start", "x", because="must be CLAUDE.md or AGENTS.md")


class RunWithAgentsMd(RulesTest):
    def setUp(self):
        super().setUp()
        self.factory("rules-file", "AGENTS.md")
        self.git("add", "-A")
        self.git("commit", "-qm", "use AGENTS.md")

    def test_memory_agent_writes_the_chosen_file_only(self):
        self.start()
        self.assertTrue(self.allowed("Edit", agent="factory-memory", file_path="AGENTS.md"))
        self.assertFalse(self.allowed("Edit", agent="factory-memory", file_path="CLAUDE.md"))
        self.assertFalse(self.allowed("Edit", agent="factory-worker", file_path="AGENTS.md"))

    def test_whole_run_learns_into_agents_md(self):
        self.type_command("--commit x")
        self.build()
        self.verify()
        self.judge()
        self.run_file("memory/report.md", "One rule.\n")
        self.learn_rule("AGENTS.md")
        self.factory("record", "memory")
        out = self.factory("finish")
        self.assertIn(f"## Rules added to AGENTS.md\n\n{RULE}", out)
        self.assertIn("`AGENTS.md` has uncommitted changes", out)
        self.assertEqual(self.git("diff", "--name-only", "main", "HEAD"), "src/app.txt")


if __name__ == "__main__":
    unittest.main()
