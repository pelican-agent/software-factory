# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""The engine and the guard know no coding tool; its adapter does all the translating."""
import json
import re
import sys
import unittest
import unittest.mock

from support import KIT, FactoryTest, attached_only

sys.path.insert(0, str(KIT / ".factory"))
import guard  # noqa: E402
from adapters import claude, tool  # noqa: E402
from adapters.event import ACTIONS, KINDS, Event  # noqa: E402

TOOL_WORDS = re.compile(r"Claude Code|CLAUDE|\.claude\b|AskUserQuestion|mcp__|PowerShell|NotebookEdit|hookSpecific|permissionDecision"
                        r"|PreToolUse|PostToolUse|UserPrompt|SubagentStop|tool_input|agent_type|session_id"
                        r"|[\"'](?:Bash|Read|Grep|Glob|Edit|Write)[\"']")


class Boundary(unittest.TestCase):
    def test_no_tool_names_outside_the_adapters(self):
        for name in ("factory.py", "check_python.py", "guard.py", "paths.py", "flows.py", "sources.py", "rules.py"):
            lines = (KIT / ".factory" / name).read_text().splitlines()
            found = [f"{name}:{number}: {line.strip()}" for number, line in enumerate(lines, 1) if TOOL_WORDS.search(line)]
            self.assertEqual(found, [])

    def test_adapter_is_complete(self):
        for part in ("NAME", "FOLDER", "OWN_FILES", "ASK_WITH", "read_event", "refuse_call", "add_note", "hold", "WORDS",
                     "agent_file", "skill_file", "RULES_FILES", "rules_file_in_use", "load_rules_from",
                     "KEY", "MODELS", "accepts_model", "same_model", "model_note", "read_usage", "read_context",
                     "connector_service", "CONNECTOR_EXAMPLE"):
            self.assertTrue(hasattr(tool, part), part)


class ClaudeEvents(unittest.TestCase):
    def read(self, name="pre", **data):
        return claude.read_event(name, json.dumps(data))

    def test_actions(self):
        for tool_name, action in (("Bash", "shell"), ("PowerShell", "shell"), ("Read", "read"), ("Glob", "search"), ("Write", "edit"),
                                  ("AskUserQuestion", "question"), ("mcp__a__get_x", "connector"), ("WebFetch", "other"),
                                  ("mcp__ccd_turn__update_plan", "display"), ("mcp__ccd_session__start_session", "connector")):
            with self.subTest(tool_name):
                self.assertEqual(self.read(tool_name=tool_name).action, action)
                self.assertIn(action, ACTIONS)

    def test_every_hook_is_an_event(self):
        for name, kind in KINDS.items():
            self.assertEqual(self.read(name).kind, kind)

    def test_what_a_call_works_on(self):
        self.assertEqual(self.read(tool_name="Bash", tool_input={"command": "ls"}).command, "ls")
        self.assertEqual(self.read(tool_name="NotebookEdit", tool_input={"notebook_path": "a.ipynb"}).paths, ("a.ipynb",))
        self.assertEqual(self.read(tool_name="mcp__my__server__get_x").operation, "get_x")

    def test_who_is_acting(self):
        worker = self.read(agent_id="1", agent_type="factory-worker")
        self.assertEqual((worker.actor, worker.is_factory_agent), ("factory-worker", True))
        main = self.read(agent_type="factory-worker")
        self.assertEqual((main.actor, main.is_factory_agent), (None, False))

    def test_missing_fields_are_harmless(self):
        event = self.read("post")
        self.assertEqual((event.session, event.answers, event.typed, event.busy), (None, {}, "", False))
        self.assertEqual(self.read("post", tool_response="an error").answers, {})


class ToolWithoutButtons(unittest.TestCase):
    def test_decisions_are_asked_for_in_words(self):
        import factory
        with unittest.mock.patch.object(factory.tool, "ASK_WITH", None):
            step = factory.ask_user("Approve?", "`Approve`", "approve the design", "approve")
        self.assertEqual(step, 'run `needs-input "approve the design by typing /factory approve"` and ask for that')


class Guard(unittest.TestCase):
    def test_every_file_of_one_edit_is_checked(self):
        """Claude Code edits one file at a time; other tools can change several at once."""
        class Run:
            rel = ".factory/runs/x"

            def in_progress(self):
                return [{"files": ["src/a.py"]}]

        def edit(*paths):
            return guard.problem_with(Event("before_tool", "s", str(KIT), "factory-worker", True, "edit", paths=paths), Run())
        self.assertIsNone(edit("src/a.py"))
        self.assertIn("src/b.py", edit("src/a.py", "src/b.py"))

    def test_the_engines_own_parts_are_protected(self):
        for path in (".factory/guard.py", ".factory/paths.py", ".factory/adapters/claude.py", ".factory/adapters"):
            event = Event("before_tool", "s", str(KIT), None, False, "shell", command=f"rm -rf {path}")
            self.assertIn(path, guard.problem_with(event, None) or "")


@attached_only
class Installed(FactoryTest):
    def test_every_part_of_the_engine_is_installed(self):
        for source in (KIT / ".factory").rglob("*.py"):
            rel = source.relative_to(KIT)
            if "runs" not in rel.parts:
                self.assertEqual((self.repo / rel).read_bytes(), source.read_bytes(), rel)


if __name__ == "__main__":
    unittest.main()
