# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""A throwaway repo with the factory attached, and helpers that play the agents' part in a run.

With FACTORY_TEST_AS_PLUGIN=1 nothing is attached and the same tests go through the plugin: its hook script, its
launcher and its names for the agents. Tests are written for an attached copy; `sh` translates both ways.
"""
import atexit
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from approve_design import SMALL_DESIGN, answer, question_in

KIT = Path(__file__).resolve().parents[1]
SESSION = "session-under-test"
AS_PLUGIN = os.environ.get("FACTORY_TEST_AS_PLUGIN") == "1"
attached_only = unittest.skipIf(AS_PLUGIN, "about files that only an attached copy has")
ENGINE, PLUGIN_ENGINE = "python3 .factory/factory.py", f'python3 "{KIT}/plugin/factory.py"'


def for_plugin(value):
    """Hook input as Claude Code sends it when the agents and the command come from the plugin."""
    if isinstance(value, dict):
        return {key: re.sub(r"^factory-", "factory:", item) if key == "agent_type" else for_plugin(item) for key, item in value.items()}
    return value.replace(ENGINE, PLUGIN_ENGINE) if isinstance(value, str) else value


def from_plugin(text):
    for engine in (PLUGIN_ENGINE, json.dumps(PLUGIN_ENGINE)[1:-1]):
        text = text.replace(engine, ENGINE)
    return re.sub(r"\bfactory:(?=[a-z])", "factory-", text.replace("/factory:run", "/factory"))


class FactoryTest(unittest.TestCase):
    template = None  # an attached repo, prepared once and copied for each test

    def setUp(self):
        self.temp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        self.repo = self.temp / "repo"
        self.env = {**os.environ, "HOME": str(self.temp / "home"), "GIT_CONFIG_GLOBAL": os.devnull,
                    "CLAUDE_PLUGIN_ROOT": str(KIT), "CLAUDE_PLUGIN_DATA": str(self.temp / "plugin data")}
        (self.temp / "home").mkdir()
        if not FactoryTest.template:
            self.prepare_repo()
            FactoryTest.template = Path(tempfile.mkdtemp()) / "repo"
            atexit.register(shutil.rmtree, FactoryTest.template.parent, ignore_errors=True)
            shutil.copytree(self.repo, FactoryTest.template, symlinks=True)
        else:
            shutil.copytree(FactoryTest.template, self.repo, symlinks=True)

    def prepare_repo(self):
        self.write("src/app.txt", "old\n")
        self.write("src/other.txt", "other\n")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "dev@example.test")
        self.git("config", "user.name", "Dev")
        self.git("add", "-A")
        self.git("commit", "-qm", "init")
        if AS_PLUGIN:
            self.factory("init")
        else:
            self.sh(str(KIT / ".factory/attach.sh"), str(self.repo))
        self.edit_json(".factory/profile.json", checks=[{"name": "test", "run": "true", "timeout": 20}])

    # ------------------------------------------------------------ files and commands

    def write(self, rel, content):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return path

    def edit_json(self, rel, **changes):
        path = self.repo / rel
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))

    def sh(self, *args, ok=True, stdin=None, cwd=None):
        through_plugin = AS_PLUGIN and args[:2] == ("python3", ".factory/factory.py")
        if through_plugin and args[2] == "hook":
            args, stdin = ("sh", str(KIT / "plugin/hook.sh"), args[3]), json.dumps(for_plugin(json.loads(stdin)))
        elif through_plugin:
            args = ("python3", str(KIT / "plugin/factory.py"), *args[2:])
        done = subprocess.run(args, cwd=cwd or self.repo, env=self.env, input=stdin, capture_output=True, text=True, timeout=60)
        if through_plugin:
            done.stdout, done.stderr = from_plugin(done.stdout), from_plugin(done.stderr)
        if ok:
            self.assertEqual(done.returncode, 0, f"{args}\n{done.stdout}{done.stderr}")
        return done

    def git(self, *args, **options):
        return self.sh("git", *args, **options).stdout.strip()

    def announce(self, args):
        """Claude Code's hook sees `start` and `resume` just before they run; returns the arguments to use."""
        if args[0] == "start" and "--session" not in args:
            args = (*args, "--session", SESSION)
        if args[0] in ("start", "resume") and "--session" in args:
            self.hook("pre", session=args[args.index("--session") + 1], tool_name="Bash",
                      tool_input={"command": f"python3 .factory/factory.py {args[0]} ..."})
        return args

    def factory(self, *args):
        return self.sh("python3", ".factory/factory.py", *self.announce(args)).stdout

    def refused(self, *args, because):
        args = self.announce(args)
        done = self.sh("python3", ".factory/factory.py", *args, ok=False)
        self.assertEqual(done.returncode, 1, f"{args} was not refused\n{done.stdout}{done.stderr}")
        self.assertIn(because, done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    # ------------------------------------------------------------ hooks

    def hook(self, event, agent=None, session=SESSION, **data):
        data = {"session_id": session, "cwd": str(self.repo), **data}
        if agent:
            data.update(agent_id="agent-1", agent_type=agent)
        return self.sh("python3", ".factory/factory.py", "hook", event, stdin=json.dumps(data), ok=False)

    def allowed(self, tool, agent=None, session=SESSION, **tool_input):
        done = self.hook("pre", agent, session, tool_name=tool, tool_input=tool_input)
        return done.returncode == 0 and '"deny"' not in done.stdout

    # ------------------------------------------------------------ a run, step by step

    @property
    def run_dir(self):
        return self.repo / ".factory/runs" / (self.repo / ".factory/runs/ACTIVE").read_text()

    def state(self):
        return json.loads((self.run_dir / "state.json").read_text())

    def run_file(self, rel, content):
        return self.write(str((self.run_dir / rel).relative_to(self.repo)), content)

    def type_command(self, text, session=SESSION):
        return self.hook("command", session=session, command_name="factory", command_args=text).stdout

    def finish(self):
        self.verify()
        self.judge()
        self.learn()
        return self.factory("finish")

    def start(self, *options):
        out = self.factory("start", "Change app", "--session", SESSION, *options)
        self.run_file("requirements.md", "# Change app\n- AC1: app says new\n- AC2: other is untouched\n")
        return out

    def design(self, **changes):
        self.run_file("design.json", {**SMALL_DESIGN, **changes})
        return self.factory("design-ok")

    def answer_design(self, choice="Approve", question=None, session=SESSION, agent=None):
        event = json.loads(answer(question or question_in(self.factory("next")), choice, session))
        return self.hook("post", agent, session, tool_name=event["tool_name"], tool_response=event["tool_response"])

    def approve(self, **changes):
        self.design(**changes)
        self.answer_design()

    def plan(self, **task):
        self.run_file("plan.json", {"tasks": [{"id": "T1", "title": "app", "goal": "say new", "files": ["src/app.txt"],
                                               "done_when": "it says new", "covers": ["AC1", "AC2"], **task}]})
        self.run_file("evals.json", {"evals": [
            {"id": "E1", "category": "correctness", "covers": ["AC1"], "run": "grep -q new src/app.txt"},
            {"id": "E2", "category": "edge_case", "covers": ["AC2"], "run": "true"},
            {"id": "E3", "category": "end_to_end", "covers": ["AC1"], "run": "grep -q new src/app.txt"}]})

    def build(self, *options):
        """From start to finished code, ready for the verifier."""
        self.start(*options)
        self.factory("checks", "--baseline")
        self.approve()
        self.plan()
        self.factory("plan-ok")
        self.factory("wave")
        self.write("src/app.txt", "new\n")
        self.factory("task-done", "T1")

    def code(self):
        return self.factory("checks").split("Code: ")[1].split()[0]

    def verify(self):
        self.run_file("verifier/report.md", f"Code: {self.code()}\nLooks right.\n")
        return self.factory("record", "verifier", "PASS")

    def judge(self):
        code = self.factory("run-evals").split("Code: ")[1].split()[0]
        self.run_file("judge/report.md", f"Code: {code}\nMeets the ask.\n")
        self.run_file("judge/grades.json", {"code": code, "requirements": [
            {"id": ac, "met": True, "evidence": "ran it"} for ac in ("AC1", "AC2")]})
        return self.factory("record", "judge", "PASS")

    def learn(self):
        self.run_file("memory/report.md", "Nothing to learn.\n")
        self.factory("record", "memory")
