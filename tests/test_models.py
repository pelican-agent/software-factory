# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""The user chooses the models, and the report names the ones the agents really ran on."""
import json
import re
import unittest

from support import KIT, FactoryTest, attached_only

OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-6"


class ModelsTest(FactoryTest):
    def in_file(self, agent):
        text = (self.repo / f".claude/agents/factory-{agent}.md").read_text()
        return re.search(r"^model: (.+)$", text, re.M).group(1)

    def setting(self):
        return json.loads((self.repo / ".factory/profile.json").read_text()).get("models")


class Choosing(ModelsTest):
    def test_defaults(self):
        out = self.factory("models")
        self.assertRegex(out, r"judge +opus +default for tier strongest")
        self.assertRegex(out, r"worker +inherit +default for tier session")
        self.assertIsNone(self.setting())

    @attached_only
    def test_agent_beats_tier_beats_default(self):
        out = self.factory("models", "strongest=claude-opus-5-5", "factory-judge=fable", "worker=sonnet")
        self.assertIn("billed as extra usage", out)
        self.assertEqual([self.in_file(name) for name in ("verifier", "judge", "worker", "memory")],
                         ["claude-opus-5-5", "fable", "sonnet", "sonnet"])
        self.assertEqual(self.setting(), {"claude": {"strongest": "claude-opus-5-5", "judge": "fable", "worker": "sonnet"}})
        self.factory("models", "judge=", "strongest=", "worker=")
        self.assertEqual([self.in_file(name) for name in ("verifier", "judge", "worker")], ["opus", "opus", "inherit"])
        self.assertIsNone(self.setting())

    @attached_only
    def test_choices_for_another_tool_are_kept(self):
        self.edit_json(".factory/profile.json", models={"codex": {"strongest": "gpt-x"}})
        self.factory("models", "worker=sonnet")
        self.factory("models", "worker=")
        self.assertEqual(self.setting(), {"codex": {"strongest": "gpt-x"}})
        self.assertEqual(self.in_file("judge"), "opus")

    @attached_only
    def test_choice_survives_an_update(self):
        self.factory("models", "strongest=claude-opus-5-5")
        self.sh(str(KIT / ".factory/attach.sh"), str(self.repo))
        self.assertEqual(self.in_file("judge"), "claude-opus-5-5")

    @attached_only
    def test_models_edited_in_the_files_of_1_0_0_become_settings(self):
        """The README of 1.0.0 told people to do that, so an update must not put them back on a dearer model."""
        for agent, model in (("judge", "sonnet"), ("worker", "haiku"), ("verifier", "opus"), ("memory", "nonsense")):
            path = self.repo / f".claude/agents/factory-{agent}.md"
            lines = [line for line in path.read_text().splitlines() if not line.startswith("# Generated")]
            path.write_text("\n".join(f"model: {model}" if line.startswith("model: ") else line for line in lines))
        out = self.sh(str(KIT / ".factory/attach.sh"), str(self.repo)).stdout
        self.assertIn("kept the models you had chosen in the agent files: judge=sonnet, worker=haiku", out)
        self.assertEqual(self.setting(), {"claude": {"judge": "sonnet", "worker": "haiku"}})
        self.assertEqual([self.in_file(name) for name in ("judge", "worker", "verifier", "memory")], ["sonnet", "haiku", "opus", "sonnet"])
        self.factory("models", "judge=")
        self.assertNotIn("kept", self.factory("generate"))
        self.assertEqual(self.in_file("judge"), "opus")

    @attached_only
    def test_mistakes_are_refused_and_change_nothing(self):
        for change, because in (("judge=opsu", "not a model name"), ("jugde=opus", "not for 'jugde'"), ("opus", "name=model"),
                                ("judge=opus\nname: x", "not a model name"), ("judge=gpt-6", "not a model name")):
            with self.subTest(change):
                self.refused("models", "worker=sonnet", change, because=because)
        self.assertIsNone(self.setting())
        self.assertEqual(self.in_file("worker"), "inherit")
        self.edit_json(".factory/profile.json", models={"claude": {"judge": 5}})
        self.refused("generate", because="not a model name")

    def test_not_during_a_run(self):
        self.start()
        self.refused("models", "judge=sonnet", because="is active")
        self.factory("models")
        self.assertFalse(self.allowed("Bash", agent="factory-worker", command="python3 .factory/factory.py models judge=haiku"))

    @attached_only
    def test_file_edited_by_hand_is_left_alone(self):
        self.write(".claude/agents/factory-judge.md", "mine\n")
        self.assertIn("factory-judge.md was edited by hand", self.factory("models", "judge=sonnet"))


@attached_only
class Skills(ModelsTest):
    """Optional: a skill the user has installed, such as ponytail for the worker."""

    def test_skill_reaches_only_its_agent(self):
        self.edit_json(".factory/profile.json", skills={"claude": {"worker": ["ponytail", "my-plugin:style"]}, "codex": {"judge": ["x"]}})
        self.factory("generate")
        with_skills = [path.name for path in self.repo.glob(".claude/agents/*.md") if "\nskills: " in path.read_text()]
        self.assertEqual(with_skills, ["factory-worker.md"])
        self.assertIn("\nskills: [ponytail, my-plugin:style]\n", (self.repo / ".claude/agents/factory-worker.md").read_text())

    def test_none_by_default(self):
        self.assertFalse(any("\nskills: " in path.read_text() for path in self.repo.glob(".claude/agents/*.md")))

    def test_mistakes_are_refused(self):
        for skills, because in (({"claude": {"wroker": ["x"]}}, "wroker"), ({"claude": {"worker": "x"}}, "must look like"),
                                ({"claude": {"worker": ["x\nmodel: haiku"]}}, "must look like"), (["x"], "must look like")):
            with self.subTest(skills):
                self.edit_json(".factory/profile.json", skills=skills)
                self.refused("generate", because=because)


class Reporting(ModelsTest):
    def agent_stops(self, agent, *models, **data):
        """An agent finishes; its transcript names the models it ran on."""
        lines = [{"type": "user", "message": {"role": "user", "content": 'try "model": "claude-haiku-9"'}}]
        lines += [{"type": "assistant", "message": {"role": "assistant", "model": model, "content": []}} for model in models]
        transcript = self.temp / f"{agent}.jsonl"
        transcript.write_text("\n".join(map(json.dumps, lines)))
        return self.hook("subagent-stop", agent=f"factory-{agent}",
                         **{"stop_hook_active": True, "agent_transcript_path": str(transcript), **data})

    def report(self):
        return self.factory("abort", "--reason", "enough").split("## Models used\n\n")[-1].split("\n\n")[0].splitlines()

    def test_report_names_each_model(self):
        self.start()
        self.agent_stops("judge", OPUS, OPUS)
        self.agent_stops("worker", SONNET)
        self.agent_stops("worker", OPUS)
        self.assertEqual(self.report(), [f"- judge: {OPUS}", f"- worker: {SONNET}, {OPUS}"])

    def test_weaker_model_than_chosen_stands_out(self):
        self.start()
        self.agent_stops("judge", SONNET)
        self.agent_stops("verifier", OPUS, "<synthetic>", SONNET)
        self.assertEqual(self.report(), [f"- **judge: {SONNET}, although `opus` was chosen**",
                                         f"- **verifier: {OPUS}, {SONNET}, although `opus` was chosen**"])

    def test_model_named_by_the_hook_itself(self):
        self.start()
        self.agent_stops("judge", agent_transcript_path="/nowhere", model=OPUS + "[1m]")
        self.assertEqual(self.report(), [f"- judge: {OPUS}"])

    def test_unknown_model_is_not_guessed(self):
        self.start()
        self.agent_stops("judge", agent_transcript_path=None)
        (self.temp / "odd.jsonl").write_text('{"type": "assistant", "model": 5}\nnot json "assistant" "model"\n')
        self.agent_stops("memory", agent_transcript_path=str(self.temp / "odd.jsonl"))
        self.assertEqual(self.report(), ["- judge: not known, Claude Code didn't say", "- memory: not known, Claude Code didn't say"])

    def test_half_written_last_line_does_not_hide_the_rest(self):
        self.start()
        line = json.dumps({"type": "assistant", "message": {"role": "assistant", "model": OPUS}})
        (self.temp / "cut.jsonl").write_text(f"{line}\n{line[:-9]}")
        self.agent_stops("judge", agent_transcript_path=str(self.temp / "cut.jsonl"))
        self.assertEqual(self.report(), [f"- judge: {OPUS}"])

    def test_chosen_model_is_the_one_from_the_start(self):
        self.factory("models", "judge=sonnet")
        self.start("--allow-dirty")
        self.agent_stops("judge", SONNET)
        self.assertEqual(self.report(), [f"- judge: {SONNET}"])

    def test_other_agents_and_sessions_are_not_recorded(self):
        self.start()
        self.hook("subagent-stop", agent="general-purpose")
        self.assertNotIn("Models used", self.factory("abort", "--reason", "x"))

    def test_agent_that_still_has_work_is_held_and_recorded(self):
        self.start()
        self.assertIn("block", self.agent_stops("judge", OPUS, stop_hook_active=False).stdout)
        self.assertEqual(self.report(), [f"- judge: {OPUS}"])


if __name__ == "__main__":
    unittest.main()
