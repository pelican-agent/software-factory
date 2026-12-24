# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Agents and the command are written once, and every coding tool's own files come from there."""
import re
import sys
import unittest

from support import KIT, FactoryTest, attached_only

sys.path.insert(0, str(KIT / ".factory"))
import guard  # noqa: E402
from adapters import tool  # noqa: E402
from sources import read_roles, read_skill  # noqa: E402

ROLES = {"factory-" + name for name in ("orchestrator", "principal-engineer", "worker", "verifier", "log-checker", "judge", "memory")}
JUDGE = ".claude/agents/factory-judge.md"


class Sources(unittest.TestCase):
    def test_sources_name_no_coding_tool(self):
        tool_words = re.compile(r"Claude|CLAUDE|\bOpus\b|\bSonnet\b|AskUserQuestion|ToolSearch|\$ARGUMENTS|(?<![\w.])/factory\b(?!\.py)")
        for path in [*(KIT / ".factory/roles").glob("*.md"), KIT / ".factory/skill.md", KIT / ".factory/writing.md"]:
            found = [f"{number}: {line}" for number, line in enumerate(path.read_text().splitlines(), 1) if tool_words.search(line)]
            self.assertEqual(found, [], path.name)

    def test_every_agent_the_engine_knows_has_a_role(self):
        self.assertEqual({role.name for role in read_roles(tool.WORDS)}, ROLES)
        self.assertLessEqual({*guard.STAGES.values(), *guard.REPORT_FOLDERS}, ROLES)

    def test_everyone_who_writes_for_others_gets_the_writing_rules(self):
        rules = (KIT / ".factory/writing.md").read_text().strip()
        without = [source.name for source in [*read_roles(tool.WORDS), read_skill(tool.WORDS)] if source.body.count(rules) != 1]
        self.assertEqual(without, ["factory-worker"])  # it writes code and replies in one line

    def test_agents_that_judge_use_the_strongest_model_and_cannot_edit(self):
        roles = {role.name: role.header for role in read_roles(tool.WORDS)}
        for name in ("factory-orchestrator", "factory-principal-engineer", "factory-verifier", "factory-judge"):
            self.assertEqual(roles[name]["tier"], "strongest", name)
        for name in ("factory-principal-engineer", "factory-verifier", "factory-judge"):
            self.assertEqual(roles[name]["access"], "report", name)


class ClaudeFiles(unittest.TestCase):
    """Claude Code skips an agent whose header it can't read, without a word, so the header is checked here."""

    def header(self, text):
        _, header, body = text.split("---\n", 2)
        lines = header.splitlines()
        self.assertRegex(lines[0], r"^# Generated from \.factory/")
        fields = {}
        for line in lines[1:]:
            self.assertRegex(line, r"^[A-Za-z-]+: \S")
            key, value = line.split(": ", 1)
            if not value.startswith('"'):
                self.assertNotRegex(value, r": | #|^[\[{&*!|>%@`']", "this value would need quotes in YAML")
            fields[key] = value
        self.assertTrue(body.strip())
        self.assertNotIn("{{", text)
        return fields

    def test_agents(self):
        for role in read_roles(tool.WORDS):
            path, text = tool.agent_file(role, tool.MODELS[role.header["tier"]])
            fields = self.header(text)
            self.assertEqual(path, f".claude/agents/{fields['name']}.md")
            self.assertIn(fields["model"], ("opus", "sonnet", "inherit"))
            self.assertEqual(fields["permissionMode"], "acceptEdits")
            self.assertTrue("tools" in fields or "disallowedTools" in fields)

    def test_only_agents_that_need_connectors_get_them(self):
        open_ended = [role.name for role in read_roles(tool.WORDS) if "\ntools: " not in tool.agent_file(role, "opus")[1]]
        self.assertEqual(open_ended, ["factory-log-checker"])

    def test_skill(self):
        path, text = tool.skill_file(read_skill(tool.WORDS))
        self.assertEqual(path, ".claude/skills/factory/SKILL.md")
        self.assertEqual(self.header(text)["disable-model-invocation"], "true")
        self.assertIn('--session "${CLAUDE_SESSION_ID}"', text)
        self.assertIn("Request: $ARGUMENTS", text)


@attached_only
class Generating(FactoryTest):
    def test_attach_installs_generated_files(self):
        expected = dict([tool.agent_file(role, tool.MODELS[role.header["tier"]]) for role in read_roles(tool.WORDS)] +
                        [tool.skill_file(read_skill(tool.WORDS))])
        for rel, text in expected.items():
            self.assertEqual((self.repo / rel).read_text(), text)
        self.assertIn("0 written", self.factory("generate"))

    def test_edited_source_reaches_the_agent(self):
        source = self.repo / ".factory/roles/judge.md"
        source.write_text(source.read_text().replace("tier: strongest", "tier: light"))
        self.assertIn("1 written", self.factory("generate"))
        self.assertIn("\nmodel: sonnet\n", (self.repo / JUDGE).read_text())

    def test_edited_writing_rules_reach_every_agent_that_has_them(self):
        (self.repo / ".factory/writing.md").write_text("- Write in haiku.\n")
        self.assertIn("7 written", self.factory("generate"))
        self.assertIn("\n- Write in haiku.\n", (self.repo / JUDGE).read_text())

    def test_setup_keeps_agent_files_the_user_edited(self):
        self.write(JUDGE, "my own judge\n")
        (self.repo / ".claude/agents/factory-memory.md").unlink()
        out = self.sh(".factory/attach.sh", ".").stdout
        self.assertIn(f"not overwritten: {JUDGE}", out)
        self.assertEqual((self.repo / JUDGE).read_text(), "my own judge\n")
        self.assertTrue((self.repo / ".claude/agents/factory-memory.md").exists())

    def test_bad_sources_are_explained(self):
        source = self.repo / ".factory/roles/judge.md"
        good = source.read_text()
        for text, because in (("no header", "must start with a header"), (good.replace("tier: strongest", "tier: best"), "needs a tier"),
                              (good + "{{magic}}", "magic"), (good.replace("description: ", "about: "), "needs a description")):
            with self.subTest(because):
                source.write_text(text)
                self.refused("generate", because=because)

    def test_not_during_a_run(self):
        self.start()
        self.refused("generate", because="is active")
        self.assertFalse(self.allowed("Bash", agent="factory-worker", command="python3 .factory/factory.py generate"))
        self.assertFalse(self.allowed("Bash", command="echo x > .factory/roles/judge.md"))
        self.assertFalse(self.allowed("Bash", command="rm .factory/skill.md"))

    def test_agents_cannot_change_any_source_during_a_run(self):
        self.start()
        sources = [path.relative_to(self.repo).as_posix() for path in sorted((self.repo / ".factory").rglob("*.md")) if "runs" not in path.parts]
        self.assertIn(".factory/writing.md", sources)
        sources += [".factory/check_python.py", *(f".factory/{path.name}" for path in (self.repo / ".factory").glob("*.py"))]
        for source in sources:
            if source == ".factory/README.md":  # documentation, it instructs nobody
                continue
            for command in (f"echo x > {source}", f"rm {source}"):
                self.assertFalse(self.allowed("Bash", agent="factory-worker", command=command), command)
            self.assertFalse(self.allowed("Write", agent="factory-worker", file_path=str(self.repo / source), content="x"), source)


if __name__ == "__main__":
    unittest.main()
