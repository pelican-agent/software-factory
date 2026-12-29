#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Software factory engine: run state, quality gates and hooks.

The agents do the thinking. This file does the parts that must not depend on an
agent's word: who may write where, whether checks and evals really passed, and
whether the code still matches what was verified. Standard library only,
Python 3.11+. Which coding tool runs the agents is the business of `adapters`, and who
may do what is in `guard.py`. Run `python3 .factory/factory.py --help` for the commands.
"""
import argparse
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import check_python

if __name__ == "__main__":
    check_python.use_recent_python(Path(__file__).resolve().parent / "runs/ACTIVE")

import flows
import guard
from adapters import tool
from adapters.event import KINDS
from flows import FlowProblem, stop_group
from paths import KIT, ROOT, checkouts, is_guest, main_checkout, overlap, owns, relative_to_root
from rules import (FLOWS_END, FLOWS_START, RULES_END, RULES_START, add_rules, learned_lines, remove_factory_parts, rule_lines,
                   split_at, split_rules)
from sources import TIERS, SourceProblem, read_roles, read_skill

ENGINE, COMMAND, AGENT = tool.WORDS["engine"], tool.WORDS["command"], tool.WORDS["agent"]  # how messages name them
FDIR = ROOT / ".factory"
RUNS = FDIR / "runs"
ACTIVE = RUNS / "ACTIVE"
REQUESTS = RUNS / "requests"  # what the user typed after /factory, per session; written by a hook only
GUARDED = RUNS / "guarded"  # sessions whose hooks saw them start or resume a run; written by a hook only
PROFILE = FDIR / "profile.json"
FLOWS = FDIR / "flows"
LOCAL = FDIR / "local.json"  # hosts and users on this machine; ignored by git
# How far a run may go, from least to most.
MODES = ("read-only", "local", "commit", "push")
MODE_MEANS = {"read-only": "nothing in the repo may change", "local": "changes stay uncommitted",
              "commit": "verified code is committed to a new branch",
              "push": "verified code is committed to a new branch and pushed"}
TICKET = re.compile(r"[A-Za-z][A-Za-z0-9_]*-\d+|https?://\S+")
COMMANDS = ("setup", "approve", "skip-logs", "status", "resume", "abort")  # words after /factory that don't describe work
# What a token costs compared with plain input, roughly the same for all models. New input is mostly
# written to the cache, and a cached token is read again cheaply on every later call.
RELATIVE_PRICE = {"new_input": 1.25, "reread": 0.05, "output": 5}  # only for agents that an older engine recorded
CATEGORIES = ("correctness", "edge_case", "end_to_end")
TRADEOFFS = ("correctness", "simplicity", "maintainability", "scalability", "cost")
# What makes a design worth a principal engineer's time before the user sees it.
REVIEW_TRIGGERS = {
    "data_migration": "database schema or data migration",
    "shared_interface": "public API or shared interface change",
    "new_dependency_or_layer": "new dependency, service or architectural layer",
    "security": "authentication, security or tenant isolation",
    "close_or_irreversible": "options are close, or hard to reverse later",
    "user_requested": "the user asked for it",
}
# Reviews of one design before the user decides. The first reads all of it, the second what changed since.
MAX_DESIGN_REVIEWS = 2
# More criteria than this are built in slices, each planned, verified and graded on its own. `max_criteria` in the profile.
MAX_CRITERIA = 30
# The user reads the page before they approve, so it has to stay short: words in `page` and `slices` together.
PAGE_WORDS = 500
# Every step of a run reads the main session again. Above this many tokens the user hears that a new session is cheaper.
FULL_SESSION = 150_000
# An eval that never ran on finished code can pass by chance. The first time, each one runs this often unless it is slow.
EVAL_RUNS, SLOW_EVAL_S = 3, 60
# An eval that asks a real AI model proves little with fewer cases of each kind. It exits with this code when the model doesn't answer.
MIN_AI_CASES, NO_MODEL = 10, 3
# After this many corrections of faulty evals the user is asked how to go on.
MAX_EVAL_CORRECTIONS = 3
# A task that covers more criteria than this has to say why it isn't split.
MAX_TASK_CRITERIA = 10
# One line on the page for each change that was not made as the principal engineer asked. The rest is in the details file.
SHORT_WORDS = 25
# Files that people read and no program does. A wrong sentence in one is corrected without a repair round.
DOCUMENT = re.compile(r"\.(?:md|markdown|rst|adoc)$|(?:^|/)(?:README|CHANGELOG)$", re.I)
# What a principal engineer may fail a design for. Every other fault has a fix they can write down, and that is `CHANGES`.
FAIL_REASONS = {"wrong-option": "another option should be built", "unmet-criterion": "no change to this option meets a criterion"}
SNAPSHOT = FDIR / "snapshot.git"
# Used only when the folder has no git; its own .gitignore files count too.
SNAPSHOT_IGNORE = [".DS_Store", ".env", ".env.*", "!.env.example", "*.pem", "*.key", "*.log", "*.rdb", "*.sqlite",
                   "*.pyc", "__pycache__/", ".venv/", "venv/", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/",
                   "node_modules/", "dist/", "build/", "target/", "out/", ".gradle/", ".next/", "coverage/",
                   "vendor/", "Pods/", ".idea/", ".vscode/"]


class Refused(Exception):
    """A gate said no. The message tells the agent what to do about it."""


# ---------------------------------------------------------------- basics

def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def load(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as e:
        raise Refused(f"{path} is not valid JSON: {e}")


def write_atomic(path, text):
    """A crash or a parallel reader sees the old file or the new one, never half of it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def save(path, data):
    write_atomic(path, json.dumps(data, indent=2) + "\n")


def load_records(path, key):
    """The list under `key`, checked to hold objects, so a malformed file is refused and not a crash."""
    data = load(path, {})
    records = data.get(key, []) if isinstance(data, dict) else None
    if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
        raise Refused(f'{path} must look like {{"{key}": [{{...}}, ...]}}')
    for record in records:
        if not isinstance(record.get("id", ""), str):
            raise Refused(f"{path}: `id` {record['id']!r} must be a string")
        for field in ("files", "covers", "depends_on"):
            value = record.get(field, [])
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise Refused(f"{path}: `{field}` of {record.get('id')} must be a list of strings")
        if not isinstance(record.get("timeout", 1), (int, float)):
            raise Refused(f"{path}: `timeout` of {record.get('id')} must be a number of seconds")
    return records


def digest(*paths):
    """Hash of file contents; a missing file counts as such."""
    h = hashlib.sha256()
    for path in map(Path, paths):
        h.update(path.name.encode() + b"\0" + (path.read_bytes() if path.exists() else b"missing") + b"\0")
    return h.hexdigest()


def has_git():
    return (ROOT / ".git").exists()


def git(*args, ok=(0,)):
    """Git on the user's repo, or on the private snapshot when the folder isn't a repo."""
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    base = ["git"] if has_git() else ["git", f"--git-dir={SNAPSHOT}", f"--work-tree={ROOT}"]
    p = subprocess.run([*base, *args], cwd=ROOT, capture_output=True, env=env)
    if p.returncode not in ok:
        raise Refused(f"git {' '.join(args)}: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout


def take_snapshot():
    """Baseline for a folder without git. Lives in .factory, never touches the user's files."""
    if not SNAPSHOT.exists():
        subprocess.run(["git", "init", "-q", "--bare", str(SNAPSHOT)], check=True, capture_output=True)
    (SNAPSHOT / "info").mkdir(exist_ok=True)
    (SNAPSHOT / "info" / "exclude").write_text("\n".join(["/" + name for name in bookkeeping()] + SNAPSHOT_IGNORE) + "\n")
    git("add", "-A", ".")
    git("-c", "user.name=factory", "-c", "user.email=factory@localhost", "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=/dev/null", "commit", "-q", "--allow-empty", "-m", "baseline")


def rules_file():
    """The name of the file that holds the learned rules, a setting of the project."""
    name = (load(PROFILE) or {}).get("rules_file", tool.RULES_FILES[0])
    if name not in tool.RULES_FILES:
        raise Refused(f"`rules_file` in .factory/profile.json must be {' or '.join(tool.RULES_FILES)}")
    return name


def read_rules():
    path = ROOT / rules_file()
    return path.read_text(encoding="utf-8") if path.exists() else ""


def bookkeeping():
    """The factory's own files, never part of the code being verified."""
    return {".factory", tool.FOLDER, tool.RULES_FILES[0], rules_file()}


def excluded(rel, names):
    return any(rel == name or rel.startswith(name + "/") for name in names)


def refs_state():
    """HEAD, current branch and every branch and tag, to notice a commit from any route."""
    try:
        head = git("rev-parse", "HEAD").decode().strip()
    except Refused:
        raise Refused("this repo has no commits yet; make a first commit yourself, then start")
    return {
        "head": head,
        "branch": git("rev-parse", "--abbrev-ref", "HEAD").decode().strip(),
        "refs": hashlib.sha256(git("for-each-ref", "refs/heads", "refs/tags")).hexdigest(),
    }


def changed_files():
    out = set(git("diff", "HEAD", "--name-only", "-z", "--no-renames").decode().split("\0"))
    out |= set(git("ls-files", "-o", "--exclude-standard", "-z").decode().split("\0"))
    skip, own = (load(PROFILE) or {}).get("ignore", []), bookkeeping()
    return sorted(f for f in out if f and not excluded(f, own) and not owns(skip, f))


def file_state(rel):
    """What a file is right now: link target, or executable bit and content, or gone."""
    p = ROOT / rel
    if p.is_symlink():
        return "L" + os.readlink(p)
    if p.is_file():
        return ("X" if os.access(p, os.X_OK) else "F") + hashlib.sha256(p.read_bytes()).hexdigest()
    return "D"


def fingerprint():
    """Hash of every change against HEAD. Any later edit changes it."""
    h = hashlib.sha256(git("rev-parse", "HEAD"))
    for rel in changed_files():
        h.update(rel.encode() + b"\0" + file_state(rel).encode() + b"\0")
    return h.hexdigest()[:16]


# ---------------------------------------------------------------- run state

def active_id():
    try:
        return ACTIVE.read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


class Run:
    def __init__(self, rid=None):
        rid = rid or active_id()
        if not rid:
            raise Refused("no active factory run")
        self.id, self.dir = rid, RUNS / rid
        self.rel = f".factory/runs/{rid}"
        self.s = load(self.dir / "state.json")
        if self.s is None:
            raise Refused(f"run {rid} has no state.json")

    def save(self):
        save(self.dir / "state.json", self.s)

    def log(self, event, **kw):
        with open(self.dir / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": now(), "event": event, **kw}) + "\n")

    def events(self, *kinds):
        path = self.dir / "events.jsonl"
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
        return [event for event in events if event["event"] in kinds]

    def events_in_slice(self, *kinds):
        """Events since the last finished slice, or of the whole run."""
        found = []
        for event in self.events("slice_done", *kinds):
            found = [] if event["event"] == "slice_done" else found + [event]
        return found

    def slices_open(self):
        """The slices of the approved design that are not finished, the one being built first."""
        return [part for part in self.s.get("slices") or [] if part["id"] not in self.s.get("slices_done", [])]

    def slice(self):
        """The slice being built now, or None when the request is built in one go."""
        return (self.slices_open() or [None])[0]

    def slices_left(self):
        return self.slices_open()[1:]

    def criteria_now(self):
        """What has to be planned, built and graded now."""
        return self.slice()["covers"] if self.slice() else criteria(self)

    def plan(self):
        plan = load(self.dir / "plan.json", {}) or {}
        if not isinstance(plan, dict):
            raise Refused(f"{self.rel}/plan.json must be an object")
        return plan

    def evals(self):
        return load_records(self.dir / "evals.json", "evals")

    def tasks(self):
        return load_records(self.dir / "plan.json", "tasks")

    def status(self, tid):
        return self.s["tasks"].get(tid, "todo")

    def in_progress(self):
        return [t for t in self.tasks() if self.status(t["id"]) == "in_progress"]

    def record(self, who):
        """The verdict, only if it was given on the code as it is right now."""
        r = self.s["records"].get(who)
        return r if r and r["fingerprint"] == fingerprint() else None

    def evals_hash(self):
        h = hashlib.sha256()
        files = [self.dir / "evals.json"]
        if (self.dir / "evals").is_dir():
            files += sorted(p for p in (self.dir / "evals").rglob("*")
                            if p.is_file() and "__pycache__" not in p.parts)
        for p in files:
            if p.exists():
                h.update(str(p.relative_to(self.dir)).encode() + b"\0" + p.read_bytes())
        return h.hexdigest()

    @property
    def rules_file(self):
        return self.s.get("rules_file", tool.RULES_FILES[0])

    @property
    def mode(self):
        return self.s.get("mode", "local")

    def check_builds(self):
        if self.mode == "read-only":
            raise Refused("this run is read-only: nothing is designed, planned or built. Run `factory.py next`.")

    def check_unchanged(self):
        """Hooks can't see every way a command writes files, so a read-only run is also checked by its result."""
        if fingerprint() != self.s["start_fingerprint"]:
            raise Refused("this run is read-only, but the code changed since it started. Look at "
                          "`factory.py diff --names`. Tell the user; don't undo anything that may be theirs.")

    def check_untouched(self):
        cur = refs_state()
        if self.s.get("shipping") and cur != self.s["baseline"]:
            raise Refused(f"the run was interrupted while committing to {self.s['shipping']}. Tell the user to look at that "
                          "branch, then close the run with `abort`.")
        if cur != self.s["baseline"]:
            raise Refused("git HEAD, branch, or refs moved since the run started. No agent "
                          "commits. Tell the user; do not try to undo it.")

    def design_hash(self):
        """Approval covers the requirements too: the same design for a different ask is a different decision."""
        return digest(self.dir / "requirements.md", self.dir / "design.json")[:12]

    def design_review(self):
        """The principal engineer's review, only if it was of the design as it is now."""
        review = self.s["design"]["review"]
        return review if review and review["design"] == self.design_hash() else None

    def design_reviews_done(self):
        """Reviews since the user last approved a design. Counted from the log, so a run from an older engine counts too."""
        done = 0
        for event in self.events("verdict", "design_approved"):
            done = 0 if event["event"] == "design_approved" else done + (event["who"] == "design-review")
        return done

    def changes_made(self):
        """Whether this version only adds the changes that the principal engineer passed the design with."""
        return self.s["design"].get("answered") == self.design_hash()

    def design_review_due(self):
        state = self.s["design"]
        if state["review_requested"]:
            return True
        if self.design_review() or self.changes_made():
            return False
        wanted = load_design(self).get("review_triggers") or state["review"]
        return bool(wanted) and self.design_reviews_done() < MAX_DESIGN_REVIEWS

    def past_reviews(self):
        """The folders with each reviewed version and its report, oldest first."""
        return sorted((self.dir / "reviews").glob("[0-9]*"), key=lambda folder: int(folder.name))

    def fixes(self):
        """The changes the principal engineer asked for, as the design makes them: corrected where it says so, and
        without those it drops. The user sees both. A corrected one keeps the first wording as `asked`."""
        design = load_design(self)
        dropped = {drop["id"] for drop in design.get("dropped_fixes") or []}
        corrected = {correction["id"]: correction for correction in design.get("corrected_fixes") or []}
        return [{**fix, **corrected[fix["id"]], "asked": fix["change"]} if fix["id"] in corrected else fix
                for fix in self.s["design"].get("fixes", []) if fix["id"] not in dropped]

    def design_checked(self):
        return self.s["design"]["checked"] == self.design_hash()

    def design_approved(self):
        return self.s["design"]["approved"] == self.design_hash()

    def check_design_approved(self):
        if not self.design_approved():
            raise Refused("the user has not approved the design as it is now. Run `factory.py next`.")

    def unowned_changes(self):
        """Files changed in this run that no task owns, however the change was made."""
        allowed = [g for t in self.tasks() for g in t.get("files", [])] + [fix["file"] for fix in self.s.get("text_fixes", [])]
        before = self.s.get("dirty_state", {})
        return [f for f in changed_files() if not owns(allowed, f) and before.get(f) != file_state(f)]

    def check_frozen(self):
        """Refuse when the rules of this run were changed while it was being judged by them."""
        if PROFILE.exists() and digest(PROFILE) != self.s.get("profile_hash", digest(PROFILE)):
            raise Refused(".factory/profile.json changed during the run, so its checks can't be trusted. "
                          "Restore it, or abort and start again with the new checks.")
        if self.s.get("requirements_hash") not in (None, digest(self.dir / "requirements.md")):
            raise Refused("requirements.md changed after the plan was accepted. Restore it. If the user wants "
                          "something different, abort and start a run for that.")
        requested = self.s.get("flows")
        if requested and requested["names"] and requested["hash"] != flows_digest(requested["names"]):
            raise Refused("a requested flow or .factory/local.json changed during the run. Restore it, or tell the user.")
        self.check_evals_frozen()

    def flow_results(self):
        """Results of the requested flows, only if they ran on the code as it is right now."""
        done = self.s["flows"]["done"]
        return done["results"] if done and done["fingerprint"] == fingerprint() else None

    def check_flows(self):
        """In a read-only run a failing flow is a finding to report, so it only has to have run. Before the last slice
        the service may not do yet what a flow needs."""
        if not self.s["flows"]["names"] or self.slices_left():
            return
        results = self.flow_results()
        if results is None:
            raise Refused("the user asked for personalised tests. Run `factory.py run-flows` on the current code first")
        failed = [result["name"] for result in results if not result["pass"]]
        if failed and self.mode != "read-only":
            raise Refused("PASS refused, these personalised tests fail: " + ", ".join(failed))

    def request_ids(self):
        return {result["name"]: result["request_id"] for result in (self.s["flows"]["done"] or {}).get("results", [])}

    def log_record(self):
        """The log check, only if it was about the latest run of the flows on the current code."""
        record = (self.s["logs"] or {}).get("record")
        return record if record and record["request_ids"] == self.request_ids() and self.flow_results() else None

    def logs_due(self):
        """What is still needed for logs the user asked for: `check`, `ask`, or None."""
        if not self.s["logs"] or self.s["logs"]["skipped"] or self.slices_left():
            return None
        record = self.log_record()
        if not record:
            return "check"
        return "ask" if record["verdict"] == "UNAVAILABLE" else None

    def check_logs(self):
        if self.logs_due():
            raise Refused("the user asked for a log check and it is not settled. Run `factory.py next`.")
        if self.mode != "read-only" and (self.log_record() or {}).get("verdict") == "FAIL":
            raise Refused("PASS refused, the log check failed")

    def check_evals_frozen(self):
        if self.s.get("evals_hash") and self.evals_hash() != self.s["evals_hash"]:
            raise Refused("the evals changed after they were frozen. If an eval is wrong, "
                          f"{AGENT}orchestrator must run `amend-evals --reason ...`.")


def profile():
    p = load(PROFILE)
    if not p or not p.get("checks"):
        raise Refused(".factory/profile.json has no checks. Run `factory.py init`, then fill in the "
                      "commands that build, lint and test this repo.")
    return p


def stay_awake():
    """Keep a Mac from going to sleep on its own until this process ends. A closed lid still wins."""
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)


def run_cmd(cmd, timeout, log):
    log.parent.mkdir(parents=True, exist_ok=True)
    start = dt.datetime.now()
    with open(log, "wb") as f:
        p = subprocess.Popen(cmd, shell=True, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            code = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = "timeout"
        finally:
            stop_group(p)
    return code, round((dt.datetime.now() - start).total_seconds(), 1)


def tail(path, n=25):
    return "\n".join(Path(path).read_text(errors="replace").splitlines()[-n:])


# ---------------------------------------------------------------- commands

MANIFESTS = ("package.json", "pom.xml", "build.gradle", "build.gradle.kts", "go.mod", "Cargo.toml", "pyproject.toml",
             "setup.py", "requirements.txt", "Gemfile", "composer.json", "mix.exs", "pubspec.yaml", "Package.swift",
             "*.sln", "*.csproj")
SKIP_DIRS = {"node_modules", "vendor", "target", "build", "dist", "venv", "Pods", "out"}


def is_project(d):
    return any(next(d.glob(m), None) for m in MANIFESTS)


def children(d):
    return sorted(x for x in d.iterdir() if x.is_dir() and not x.name.startswith(".") and x.name not in SKIP_DIRS)


def tool_words():
    return {**tool.WORDS, "rules_file": f"`{rules_file()}`"}


def tool_files():
    """The agents and the factory command as the coding tool wants them: path to text."""
    roles, models = read_roles(tool_words()), agent_models()
    skills = skill_settings(roles)
    return dict([tool.agent_file(role, models[role.name], skills.get(short_name(role.name), ())) for role in roles] + [tool.skill_file(read_skill(tool_words()))])


def short_name(agent):
    return agent[len("factory-"):] if agent.startswith("factory-") else agent


def model_settings(changes=None):
    """The user's own choices for this coding tool: a tier or an agent to a model name."""
    everything = (load(PROFILE) or {}).get("models", {})
    settings = {**(everything.get(tool.KEY, {}) if isinstance(everything, dict) else {}), **(changes or {})}
    names = {*TIERS, *(short_name(role.name) for role in read_roles(tool_words()))}
    for name, model in settings.items():
        if name not in names:
            raise Refused(f"models can be set for a tier or an agent, not for {name!r}. Use one of: {', '.join(sorted(names))}")
        if model and not (isinstance(model, str) and tool.accepts_model(model)):
            raise Refused(f"{model!r} is not a model name {tool.NAME} knows")
        if model and is_guest() and model not in tool.PLUGIN_MODELS:
            raise Refused(f"the plugin can use {', '.join(tool.PLUGIN_MODELS)}, not {model!r}. Other models need a copy of the factory in the project")
    return {name: model for name, model in settings.items() if model}


def skill_settings(roles):
    """Skills the user has installed and wants an agent to start with: agent to skill names."""
    everything = (load(PROFILE) or {}).get("skills", {})
    settings = everything.get(tool.KEY, {}) if isinstance(everything, dict) else None
    agents = {short_name(role.name) for role in roles}
    if not isinstance(settings, dict) or not all(
            isinstance(names, list) and all(isinstance(name, str) and re.fullmatch(r"[\w-]+(?::[\w-]+)?", name) for name in names)
            for names in settings.values()):
        raise Refused(f'`skills` in .factory/profile.json must look like {{"{tool.KEY}": {{"worker": ["skill-name"]}}}}')
    unknown = sorted(set(settings) - agents)
    if is_guest() and settings:
        print("note: `skills` in .factory/profile.json needs a copy of the factory in the project, so the plugin leaves it out")
    if unknown:
        raise Refused(f"`skills` in .factory/profile.json names unknown agents: {', '.join(unknown)}. Use {', '.join(sorted(agents))}")
    return settings


def agent_models():
    """The model each agent is meant to run on: its own setting, else its tier's, else the default."""
    settings = model_settings()
    return {role.name: settings.get(short_name(role.name)) or settings.get(role.header["tier"]) or tool.MODELS[role.header["tier"]]
            for role in read_roles(tool_words())}


def cmd_models(a):
    """Show the model of each agent, after changing some if asked."""
    changes = {}
    for change in a.changes:
        name, equals, model = change.partition("=")
        if not equals:
            raise Refused(f"write changes as name=model, such as strongest=... or worker=...; {change!r} is not one")
        changes[short_name(name)] = model
    if changes:
        if active_id():
            raise Refused(f"run {active_id()} is active; its models can't change during it")
        before, settings, current = tool_files(), model_settings(changes), load(PROFILE) or {}
        others = {key: value for key, value in (current.get("models") or {}).items() if key != tool.KEY}
        current["models"] = {**others, **({tool.KEY: settings} if settings else {})}
        save(PROFILE, {key: value for key, value in current.items() if key != "models" or value})
        replace_generated(before)
        keep_if_possible()
        for note in dict.fromkeys(filter(None, map(tool.model_note, changes.values()))):
            print("note: " + note)
    models, settings = agent_models(), model_settings()
    for role in read_roles(tool_words()):
        name, tier = short_name(role.name), role.header["tier"]
        source = "set for this agent" if name in settings else f"set for tier {tier}" if tier in settings else f"default for tier {tier}"
        print(f"{name:20} {models[role.name]:24} {source}")


def usage_rows(r):
    """Who used how many tokens in this run: the main session, then each agent that was launched."""
    main = [tool.read_usage(path, dt.datetime.fromisoformat(r.s["started"])) for path in r.s.get("transcripts", []) if path]
    main = [usage for usage in main if usage]
    rows = [("your session", {kind: sum(usage[kind] for usage in main) for kind in main[0]} if main else None)]
    launches = {event.get("id"): event for event in r.events("agent_done")}  # an agent that was sent back stops twice
    return rows + [(short_name(event["agent"]), event.get("usage")) for event in launches.values()]


def relative_cost(usage):
    return usage["weighted"] if "weighted" in usage else sum(usage[kind] * price for kind, price in RELATIVE_PRICE.items())


def cost_so_far(r):
    """What the run used until now and who used it, in one sentence, with the total. The total is None if nothing is known."""
    shares = {}
    for name, usage in usage_rows(r):
        if usage:
            shares[name] = shares.get(name, 0) + relative_cost(usage)
    total = sum(shares.values())
    if not total:
        return "", None
    parts = ", ".join(f"{name.replace('-', ' ')} {100 * share / total:.0f}%" for name, share in sorted(shares.items(), key=lambda item: -item[1]))
    return f"Used so far: {rounded(total)} tokens, counted as plain input ({parts}).", total


def rounded(tokens):
    return f"about {tokens / 1_000_000:.1f}M" if tokens >= 1_000_000 else f"about {tokens / 1000:.0f}k"


def full_session(transcript):
    """What a full session costs, or an empty string while it is not full or nothing is known."""
    held = tool.read_context(transcript)
    if not held or held < FULL_SESSION:
        return ""
    return f"This session holds {rounded(held)} tokens, and every further step reads them again."


def move_note(r):
    """How to go on in a cheaper session, for the moments at which the user is asked something or a part is finished."""
    full = full_session((r.s.get("transcripts") or [None])[-1])
    return full and f"{full} To save them, type `{tool.WORDS['command']} resume` in a new session in this folder. The run goes on there."


def usage_report(r):
    rows = usage_rows(r)
    known = [(name, usage) for name, usage in rows if usage]
    if not known:
        return []
    total = sum(relative_cost(usage) for _, usage in known)
    lines = ["", "## Tokens used", "", "| Who | Calls | Written | New to read | Read again | Share of cost |", "|---|---|---|---|---|---|"]
    for name, usage in known:
        lines.append(f"| {name} | {usage['calls']} | {usage['output']:,} | {usage['new_input']:,} | {usage['reread']:,} "
                     f"| {100 * relative_cost(usage) / total:.0f}% |")
    lines += ["", f"Together {rounded(total)} tokens, counted as plain input of the model each one ran on. The share is an estimate from usual price ratios."]
    unknown = [name for name, usage in rows if not usage]
    return lines + ([f"Not counted, because {tool.NAME} didn't say: {', '.join(unknown)}."] if unknown else [])


def cmd_usage(a):
    """Tokens of the active run, the last one, or the one named."""
    runs = sorted(path.parent.name for path in RUNS.glob("*/state.json"))
    if not runs:
        raise Refused("no factory runs yet")
    r = Run(a.run or active_id() or runs[-1])
    print("\n".join([f"{r.id}: {r.s['title']}", *(usage_report(r) or ["", "nothing is known about this run's tokens"])]))


def model_report(r):
    """Which model each agent really ran on, so that a silent downgrade doesn't stay silent."""
    used = {}
    for event in r.events("agent_done"):
        used.setdefault(event["agent"], {}).update(dict.fromkeys(event["models"]))
    lines = []
    for agent, models in used.items():
        wanted, name = r.s.get("models", {}).get(agent), short_name(agent)
        others = [model for model in models if wanted and not tool.same_model(wanted, model)]
        if not models:
            lines.append(f"- {name}: not known, {tool.NAME} didn't say")
        elif others:
            lines.append(f"- **{name}: {', '.join(models)}, although `{wanted}` was chosen**")
        else:
            lines.append(f"- {name}: {', '.join(models)}")
    return ["", "## Models used", "", *lines] if lines else []


def cmd_rules_file(a):
    """Make sure the rules file has the factory's section, after moving it to another file if asked."""
    if active_id():
        raise Refused(f"run {active_id()} is active; its rules file can't change during it")
    current, wanted = rules_file(), a.name or rules_file()
    if wanted not in tool.RULES_FILES:
        raise Refused(f"the rules file can be {' or '.join(tool.RULES_FILES)}")
    old_path, path = ROOT / current, ROOT / wanted
    generated, learned = tool_files(), learned_lines(read_rules())
    text = path.read_text(encoding="utf-8") if path.exists() else f"# {wanted}\n"
    if not split_rules(text) and (RULES_START in text or RULES_END in text):
        raise Refused(f"{wanted} must hold {RULES_START} and {RULES_END} once each, in that order, or not at all")
    docs = (load(PROFILE) or {}).get("conventions", [])
    if docs and not path.exists() and docs[0] != wanted:
        text += f"\nRead {docs[0]} before changing code.\n"
    path.write_text(add_rules(text, learned), encoding="utf-8")
    if wanted != current:
        if old_path.exists() and not old_path.samefile(path):
            old_path.write_text(remove_factory_parts(old_path.read_text(encoding="utf-8")), encoding="utf-8")
        save(PROFILE, {**(load(PROFILE) or {}), "rules_file": wanted})
        sync_flow_section()
        replace_generated(generated)
        print(f"learned rules are now in {wanted}")
    linked = tool.load_rules_from(ROOT, wanted)
    if linked:
        print(linked)


def replace_generated(before):
    """Write the tool's files again after a setting changed, except those the user has edited."""
    if is_guest():  # its agents come with the plugin, and a launch names the model
        return
    for rel, text in tool_files().items():
        path = ROOT / rel
        if not path.exists() or path.read_text(encoding="utf-8") == before[rel]:
            write_atomic(path, text)
        elif path.read_text(encoding="utf-8") != text:
            print(f"{rel} was edited by hand, so it was left alone. Make this change there yourself.")


def adopt_edited_models():
    """Before 1.1.0, models were chosen by editing the agent files. Turn that into settings before writing them anew."""
    settings, adopted = model_settings(), {}
    for role in read_roles(tool_words()):
        name, path = short_name(role.name), ROOT / tool.agent_file(role, "")[0]
        model = tool.model_edited_in(path.read_text(encoding="utf-8")) if path.exists() else None
        if model and tool.accepts_model(model) and model != agent_models()[role.name] and name not in settings:
            adopted[name] = model
    if adopted:
        current = load(PROFILE) or {}
        save(PROFILE, {**current, "models": {**(current.get("models") or {}), tool.KEY: {**settings, **adopted}}})
        print("kept the models you had chosen in the agent files: " + ", ".join(f"{name}={model}" for name, model in adopted.items()))


def cmd_generate(a):
    """Write the agents and the factory command as files the coding tool loads."""
    if a.plugin:
        return generate_plugin()
    if is_guest():
        raise Refused("the plugin brings its own agents, so there is nothing to generate")
    if active_id():
        raise Refused(f"run {active_id()} is active; its agents can't change during it")
    if not a.keep:
        adopt_edited_models()
    files, written, kept = tool_files(), [], []
    for rel, text in files.items():
        path = ROOT / rel
        if path.exists() and path.read_text(encoding="utf-8") == text:
            continue
        if path.exists() and a.keep:
            kept.append(rel)
            continue
        write_atomic(path, text)
        written.append(rel)
    print(f"{len(files)} files for {tool.NAME}: {len(written)} written, {len(files) - len(written)} left as they were")
    if kept:
        print("different from .factory/roles and .factory/skill.md, and not overwritten: " + ", ".join(kept))


def generate_plugin():
    """The agents and the command of the plugin. They are the same in every project, so they are kept in this repo."""
    words = tool.plugin_words()
    files = [tool.agent_file(role, tool.MODELS[role.header["tier"]], plugin=True) for role in read_roles(words)]
    files.append(tool.skill_file(read_skill(words), plugin=True))
    for rel, text in files:
        write_atomic(KIT / rel, text)
    print(f"{len(files)} plugin files written")


def keep_out_of_git(folder=FDIR):
    """In a project without its own copy, nothing shows up in git until the team decides to share it."""
    ignore = folder / ".gitignore"
    if not (folder / "profile.json").exists() and not ignore.exists():
        folder.mkdir(exist_ok=True)
        ignore.write_text("# Nothing here is shared. To share the checks and personalised tests with your team, replace the\n"
                          "# last line with: runs/, snapshot.git/ and local.json, each on its own line.\n*\n", encoding="utf-8")


def prepare_project():
    """First use in a project without its own copy: find the checks, or take over the settings of the main checkout."""
    if PROFILE.exists():
        return
    keep_out_of_git()
    known = next((folder / ".factory" for folder in checkouts()[1:] if (folder / ".factory/profile.json").exists()), None)
    if not known:
        return cmd_init(argparse.Namespace(force=False))
    copy_settings(known, FDIR)
    print(f"took the factory's settings over from {known.parent}")


def copy_settings(source, target):
    for path in (source / "profile.json", source / "local.json", *(source / "flows").glob("*.json")):
        if path.exists():
            write_atomic(target / path.relative_to(source), path.read_text(encoding="utf-8"))


def keep_settings(replace=True):
    """Save the settings of a worktree in the repo's main folder, so that later worktrees have them too.

    Returns what happened. A project with its own copy keeps them in git instead.
    """
    main = main_checkout() if is_guest() else None
    if not main:
        return "the settings are in this folder's .factory, where they stay"
    target = main / ".factory"
    if has_git() and git("ls-files", ".factory/profile.json"):
        return "the settings are shared through git, so commit them on this branch"
    if (target / "factory.py").exists():
        return f"{main} has its own copy of the factory, so its settings were left alone"
    if (target / "profile.json").exists() and not replace:
        return f"{main} already has settings"
    active = target / "runs/ACTIVE"
    if active.exists() and active.read_text(encoding="utf-8").strip():
        raise Refused(f"a run is active in {main}, and its settings can't change during it. Try again when it is finished")
    keep_out_of_git(target)
    copy_settings(FDIR, target)
    return f"settings kept in {main}, for every worktree of this repo"


def cmd_keep_settings(a):
    print(keep_settings())


def keep_if_possible():
    """After a change that already counts in this worktree."""
    try:
        keep_settings()
    except Refused as e:
        print(f"note: changed in this worktree only. {e}")


def cmd_init(a):
    if PROFILE.exists() and not a.force:
        print(".factory/profile.json exists; use --force to detect again")
        return
    langs, checks, seen = [], [], set()
    # The root project; without one, a monorepo's projects up to two folders down.
    dirs = [ROOT] if is_project(ROOT) else [
        d for c in children(ROOT) for d in ([c] if is_project(c) else [g for g in children(c) if is_project(g)])]
    for d in dirs:
        detect(d, langs, checks, seen)
    if not checks and (ROOT / "Makefile").exists():
        targets = re.findall(r"^(lint|check|test|build)\s*:", (ROOT / "Makefile").read_text(errors="replace"), re.M)
        checks += [{"name": t, "run": f"make {t}", "timeout": 1200} for t in dict.fromkeys(targets)]
    docs = [d for d in ("CONTRIBUTING.md", "ARCHITECTURE.md", "AGENTS.md", "README.md", "docs") if (ROOT / d).exists()]
    in_use = tool.rules_file_in_use(ROOT)
    save(PROFILE, {"languages": sorted(set(langs)), "checks": checks, "conventions": docs, "ignore": [],
                   "max_parallel_workers": 3, "max_repair_rounds": 3, "max_criteria": MAX_CRITERIA, "notes": [],
                   **({"rules_file": in_use} if in_use != tool.RULES_FILES[0] else {})})
    print(f"detected {', '.join(sorted(set(langs))) or 'no language'}; "
          f"checks: {', '.join(c['run'] for c in checks) or 'NONE, `{COMMAND} setup` will help you add them'}")


def detect(base, langs, checks, seen):
    where = base.relative_to(ROOT).as_posix()

    def add(name, run, timeout=600):
        if where != ".":
            name, run = f"{where}: {name}", f"cd {shlex.quote(where)} && {run}"
        if run not in seen:
            seen.add(run)
            checks.append({"name": name, "run": run, "timeout": timeout})

    has = lambda *n: any((base / x).exists() for x in n)
    if has("package.json"):
        pkg = load(base / "package.json", {})
        deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
        langs.append("TypeScript" if has("tsconfig.json") or "typescript" in deps else "JavaScript")
        pm = ("pnpm" if has("pnpm-lock.yaml") else "yarn" if has("yarn.lock")
              else "bun" if has("bun.lock", "bun.lockb") else "npm")
        scripts = pkg.get("scripts", {})
        for s in ("lint", "typecheck", "type-check", "test", "build", "test:e2e", "e2e"):
            if s in scripts and "no test specified" not in scripts[s]:
                add(s, f"{pm} run {s}", 1200 if "e2e" in s else 600)
    if has("pom.xml"):
        langs.append("Kotlin" if has("src/main/kotlin") else "Java")
        add("verify", ("./mvnw" if has("mvnw") else "mvn") + " -B -q verify", 1800)
    if has("build.gradle", "build.gradle.kts"):
        langs.append("Kotlin" if has("src/main/kotlin") else "Java")
        add("build", ("./gradlew" if has("gradlew") else "gradle") + " build", 1800)
    if has("go.mod"):
        langs.append("Go")
        add("vet", "go vet ./...")
        add("test", "go test ./...", 1200)
        add("build", "go build ./...")
    if has("Cargo.toml"):
        langs.append("Rust")
        add("clippy", "cargo clippy --all-targets -- -D warnings", 1200)
        add("test", "cargo test", 1200)
    if has("pyproject.toml", "setup.py", "requirements.txt"):
        langs.append("Python")
        cfg = "".join((base / f).read_text(errors="replace") for f in
                      ("pyproject.toml", "requirements.txt", "requirements-dev.txt", "setup.cfg") if has(f))
        tests = [p for t in ("tests", "test") if has(t) for p in (base / t).rglob("*.py")]
        pre = "uv run " if has("uv.lock") else "poetry run " if has("poetry.lock") else ""
        if "ruff" in cfg or has("ruff.toml"):
            add("lint", pre + "ruff check .")
        if "mypy" in cfg or has("mypy.ini"):
            add("types", pre + "mypy .")
        uses = "pytest" in cfg or has("pytest.ini", "conftest.py", "tests/conftest.py")
        if uses or any("import pytest" in p.read_text(errors="replace") for p in tests):
            add("test", pre + "pytest -q", 1200)
        elif tests:
            py = "uv run python" if pre.startswith("uv") else "poetry run python" if pre else "python3"
            add("test", f"{py} -m unittest discover -s {tests[0].relative_to(base).parts[0]} -t .", 1200)
    if has("Gemfile"):
        langs.append("Ruby")
        add("test", "bundle exec rspec" if has("spec") else "bundle exec rake test", 1200)
    if has("composer.json"):
        langs.append("PHP")
        add("test", "vendor/bin/phpunit", 1200)
    if has("mix.exs"):
        langs.append("Elixir")
        add("test", "mix test", 1200)
    if has("pubspec.yaml"):
        langs.append("Dart")
        tool = "flutter" if "flutter" in (base / "pubspec.yaml").read_text(errors="replace") else "dart"
        add("analyze", f"{tool} analyze")
        add("test", f"{tool} test", 1200)
    if has("Package.swift"):
        langs.append("Swift")
        add("test", "swift test", 1200)
    if list(base.glob("*.sln")) + list(base.glob("*.csproj")):
        langs.append("C#")
        add("test", "dotnet test", 1200)


def parse_request(text):
    """Split what the user typed after /factory into options and the work itself.

    Options count only in front, or behind a lone ticket key or link, so that a request *about* a
    `--push` flag is never taken for permission to push. Raises Refused for unclear options.
    """
    words, modes, flow_names, logs = text.split(), set(), [], False

    def take_options():
        nonlocal logs
        while words and words[0].startswith("--"):
            option, equals, value = words.pop(0)[2:].partition("=")
            if option in MODES:
                modes.add(option)
            elif option == "logs":
                logs = True
            elif option == "flows":
                if not equals and words and not words[0].startswith("--"):
                    value = words.pop(0)
                names = value.split(",")
                if not all(names):
                    raise Refused("--flows needs names, such as `--flows create-order,refund`, or `--flows all`.")
                flow_names.extend(names)
            else:
                raise Refused(f"unknown option --{option}. Options go before the request: --read-only, --commit, --push, "
                              "--flows <names>, --logs.")

    take_options()
    if len(words) > 1 and TICKET.fullmatch(words[0]) and words[1].startswith("--"):
        ticket = words.pop(0)
        take_options()
        words.insert(0, ticket)
    if len(modes) > 1:
        raise Refused("choose one of --read-only, --commit and --push.")
    return {"mode": modes.pop() if modes else "local", "flows": flow_names, "logs": logs,
            "ignored": [word for word in words if word.startswith("--") and word[2:] in (*MODES, "flows", "logs")]}


def request_file(session):
    return REQUESTS / (re.sub(r"[^\w-]", "_", session or "none") + ".json")


def check_guarded(session):
    """Refuse to run where no hook is watching: every rule about who may do what would silently be off."""
    seen = GUARDED / request_file(session).name
    if not session or not seen.exists():
        raise Refused("the factory's hooks did not see this command, so nothing would guard the run. Run it once more as one plain command, "
                      "exactly as your instructions write it, with `--session`. If that is refused too, the folder is not trusted, or the "
                      "factory was attached or installed after this session began: tell the user to trust the folder and open a new session in it.")
    proof = load(seen, {})
    seen.unlink()
    return proof


def choose_mode(asked, request):
    """The user's typed option sets the limit. An agent may go lower than that, never higher."""
    allowed = request.get("mode", "local")
    if asked and MODES.index(asked) > MODES.index(allowed):
        raise Refused(f"only the user can choose `{asked}`, by typing `{COMMAND} --{asked} <request>`. "
                      f"This run may go as far as `{allowed}`.")
    return asked or allowed


def push_remote():
    """The remote of the current branch, else origin, else the only one."""
    names = git("remote").decode().split()
    branch = git("rev-parse", "--abbrev-ref", "HEAD").decode().strip()
    tracked = git("config", "--get", f"branch.{branch}.remote", ok=(0, 1)).decode().strip()
    for name in (tracked, "origin"):
        if name in names:
            return name
    if len(names) == 1:
        return names[0]
    raise Refused("--push needs a git remote, and " + ("there is none." if not names else "it is unclear which one to use: "
                  + ", ".join(names) + ".") + " Tell the user, or start with `--mode local`.")


# ---------------------------------------------------------------- personalised tests

def flows_digest(names):
    return digest(LOCAL, *(FLOWS / f"{name}.json" for name in names))


def available_flows():
    return sorted(path.stem for path in FLOWS.glob("*.json"))


def choose_flows(names, mode):
    """The requested flows, checked so that a run doesn't discover hours later that one can't work."""
    if not names:
        return []
    known, databases = flows.load_flows(FLOWS), flows.load_databases(LOCAL)
    names = sorted(known) if "all" in names else list(dict.fromkeys(names))
    unknown = [name for name in names if name not in known]
    if unknown or not names:
        raise Refused(f"no flow called {', '.join(unknown) or 'anything'}. Available: {', '.join(known) or 'none; `{COMMAND} setup` adds them'}")
    for name in names:
        if mode == "read-only" and known[name]["writes"]:
            raise Refused(f"flow {name} changes data, so it can't be part of a read-only run. Ask the user whether to leave it out.")
        for step in known[name]["steps"]:
            if "db" in step:
                flows.database_for(step["db"], databases)
    return names


def choose_logs(names):
    """The requested flows whose logs can be checked. Refuses when that would check nothing."""
    known = flows.load_flows(FLOWS) if names else {}
    with_logs = [name for name in names if known[name].get("logs")]
    if not with_logs:
        raise Refused("a log check follows personalised tests, so it needs `--flows` with a flow that has `logs`. "
                      + (f"None of {', '.join(names)} has it; `{COMMAND} setup` can add it." if names else ""))
    return with_logs


def record_logs(r, verdict):
    results = r.flow_results()
    if not r.s["logs"]:
        raise Refused("the user did not ask for a log check in this run")
    if not results:
        raise Refused("the personalised tests have not run on the current code, so there are no logs to check yet")
    require_current_report(r, "log-check", "Code", fingerprint())
    found = {entry.get("name"): entry for entry in load_records(r.dir / "log-check" / "result.json", "flows")}
    problems = []
    for name in r.s["logs"]["names"] if verdict == "PASS" else []:
        entry = found.get(name, {})
        lines = [line for line in entry.get("lines") or [] if isinstance(line, str)]
        logs = flows.load_flows(FLOWS)[name]["logs"]
        problems += [f"{name}: {problem}" for problem in flows.missing_from_logs(logs, r.request_ids()[name], lines)]
    if problems:
        raise Refused("PASS refused:\n  - " + "\n  - ".join(problems))
    r.s["logs"]["record"] = {"verdict": verdict, "request_ids": r.request_ids(), "at": now()}
    r.save()
    r.log("verdict", who="logs", verdict=verdict)
    print(f"logs: {verdict} recorded")


def skip_logs(r):
    """Called by hooks only, on the user's own choice. Returns what to tell the main session."""
    if r.logs_due() != "ask":
        return "There is no unavailable log check to skip."
    r.s["logs"]["skipped"], r.s["waiting"] = True, None
    r.save()
    r.log("logs_skipped")
    return "The user chose to go on without the logs. The report will say they were not verified.\n" + next_step(r)


def logs_question(r):
    return f"The logs can't be checked. Go on without them? [run {r.id}]"


def log_report(r):
    if not r.s.get("logs"):
        return []
    record = r.log_record()
    verdict = "NOT VERIFIED, logs were unavailable and you chose to go on" if r.s["logs"]["skipped"] else (
        "NOT VERIFIED" if not record or record["verdict"] == "UNAVAILABLE" else record["verdict"].lower() if record["verdict"] == "PASS"
        else "FAIL")
    return ["", f"Logs of {', '.join(r.s['logs']['names'])}: {verdict}. Looked up by an agent; the lines are in {r.rel}/log-check/"]


def flow_section():
    """The part of the rules file that remembers the flows. It names databases by label only, since the file is shared."""
    lines, run = [], (COMMAND if is_guest() else ENGINE) + " flow run"  # the plugin's own path differs per machine and version
    for name, flow in flows.load_flows(FLOWS).items():
        databases = sorted({step["db"] for step in flow["steps"] if "db" in step})
        facts = ([f"database: {', '.join(databases)}"] if databases else []) + ["writes data" if flow["writes"] else "reads only"]
        lines += [f"- `{name}`: {flow['description']} ({'; '.join(facts)})", f"  Run: `{run} {name}`"]
    if not lines:
        return ""
    return "\n".join([FLOWS_START, "### Personalised tests", "",
                      "Run these only when the user asks. Never run them on your own. Defined in `.factory/flows/`; "
                      f"`{COMMAND} setup` adds or changes them.", "", *lines, FLOWS_END])


def sync_flow_section():
    """Make the rules file match the flow files. Returns whether it changed."""
    old, section = read_rules(), flow_section()
    parts = split_at(old, FLOWS_START, FLOWS_END)
    if not parts and (FLOWS_START in old or FLOWS_END in old):
        raise Refused(f"{rules_file()} must hold {FLOWS_START} and {FLOWS_END} once each, in that order, or not at all")
    if parts:
        before, _, after = parts
        new = before + section + after if section else before.rstrip() + "\n" + after.lstrip("\n")
    else:
        new = old.rstrip() + "\n\n" + section + "\n" if section else old
    if new != old:
        (ROOT / rules_file()).write_text(new, encoding="utf-8")
    return new != old


def cmd_flow(a):
    """Outside a run: look after the flows, or run some because the user asked."""
    if a.action in ("run", "sync") and active_id():
        raise Refused("a factory run is active. Its requested flows run with `run-flows`, and flows can't change during it.")
    if a.action == "databases":
        for host, port, database, user in flows.known_databases():
            print(f"host={host} port={port} database={database} user={user}")
        if flows.password_file_problem():
            print("warning: " + flows.password_file_problem())
        return
    known = flows.load_flows(FLOWS)
    if a.action == "sync":
        flows.load_databases(LOCAL)
        changed = sync_flow_section()
        keep_if_possible()
        print(f"{len(known)} flows are valid; {rules_file()} " + ("updated" if changed else "already up to date"))
    elif a.action == "list":
        for name, flow in known.items():
            print(f"{name}: {flow['description']}")
        if not known:
            print(f"no flows yet; `{COMMAND} setup` adds them")
    else:
        if not a.names:
            raise Refused("name the flows to run, or `all`")
        results = run_flows(choose_flows(a.names, "local"), RUNS / "flow-logs")
        if not all(result["pass"] for result in results):
            sys.exit(1)


def run_flows(names, log_folder):
    known, databases = flows.load_flows(FLOWS), flows.load_databases(LOCAL)
    results = [flows.run_flow(known[name], databases, ROOT, log_folder) for name in names]
    for result in results:
        if not result["tests_this_code"]:
            print(f"note: {result['name']} called a service that was already running at {result['base_url']}, "
                  "which may not be this code")
    return results


def cmd_run_flows(a):
    r = Run()
    r.check_frozen()
    if not r.s["flows"]["names"]:
        raise Refused("the user did not ask for personalised tests in this run, so none may run")
    before = fingerprint()
    results = run_flows(r.s["flows"]["names"], r.dir / "logs")
    if fingerprint() != before:
        raise Refused("running the flows changed source files, so their result doesn't count. Report it.")
    r.s["flows"]["done"] = {"fingerprint": before, "at": now(), "results": results}
    r.save()
    r.log("flows", failed=[result["name"] for result in results if not result["pass"]])
    print(f"Code: {before}")


def flow_report(r):
    """Say plainly what the personalised tests do and don't prove, also when they weren't asked for."""
    asked = r.s.get("flows") or {"names": [], "done": None}
    if not asked["names"]:
        available = available_flows()
        return ["", "## Personalised tests", "", f"Available, not requested: {', '.join(available)}"] if available else []
    results = {result["name"]: result for result in (asked["done"] or {}).get("results", [])}
    lines = ["", "## Personalised tests", ""]
    for name in asked["names"]:
        result = results.get(name)
        lines.append(f"- {name}: " + ("not run" if not result else "pass" if result["pass"] else f"FAIL, {result['problem']}"))
        if result and not result["tests_this_code"]:
            lines.append(f"  - Ran against the service already running at {result['base_url']}. It does not prove this change works.")
    return lines + log_report(r)


def progress_tools(prof):
    """The connector calls the user named for posting progress. They belong to one service, so that it stays one channel."""
    names = prof.get("progress_tools", [])
    if not isinstance(names, list) or not all(isinstance(name, str) and tool.connector_service(name) for name in names):
        raise Refused('`progress_tools` in .factory/profile.json must be a list of full tool names, such as ["' + tool.CONNECTOR_EXAMPLE + '"]')
    if len({tool.connector_service(name) for name in names}) > 1:
        raise Refused("`progress_tools` in .factory/profile.json names more than one service; progress goes to one channel only")
    return names


def cmd_start(a):
    if active_id():
        raise Refused(f"run {active_id()} is still active. Use `resume` to continue it or `abort` to close it.")
    proof = check_guarded(a.session)
    prof = profile()
    keep_settings(replace=False)  # setup may have been done before there was a way to keep it
    request = load(request_file(a.session), {})
    mode = choose_mode(a.mode, request)
    ships = mode in ("commit", "push")
    channel = progress_tools(prof)
    if ships and not has_git():
        raise Refused(f"--{mode} needs a git repository. Tell the user, or start with `--mode local`.")
    remote = push_remote() if mode == "push" else None
    flow_names = choose_flows([*request.get("flows", []), *a.flows.split(",")] if a.flows else request.get("flows", []), mode)
    log_names = choose_logs(flow_names) if a.logs or request.get("logs") else []
    if mode != "read-only":
        try:
            sync_flow_section()
        except FlowProblem as e:  # a broken flow nobody asked for must not stop the work
            print(f"note: {rules_file()} was not updated. {e}")
    if not has_git():
        take_snapshot()
    base = refs_state()
    dirty = changed_files()
    if dirty and ships:
        raise Refused(f"--{mode} needs a clean working tree, so that only this run's work is committed. Changed now:\n  "
                      + "\n  ".join(dirty[:30]) + "\nAsk the user to commit or stash these first, or start with `--mode local`.")
    if dirty and not a.allow_dirty and mode != "read-only":
        raise Refused("the working tree already has uncommitted changes:\n  " + "\n  ".join(dirty[:30]) +
                      "\nThe factory would mix its work with them. Ask the user whether to commit or stash "
                      "them first, or to go on anyway (`--allow-dirty`).")
    slug = re.sub(r"[^a-z0-9]+", "-", a.title.lower()).strip("-")[:40] or "run"
    rid = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + slug
    d = RUNS / rid
    for sub in ("design-review", "evals", "verifier", "log-check", "judge", "memory", "logs"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    (d / "rules-before.md").write_text(read_rules(), encoding="utf-8")
    save(d / "state.json", {
        "id": rid, "title": a.title, "mode": mode, "remote": remote, "rules_file": rules_file(), "models": agent_models(),
        "transcripts": [proof.get("transcript")], "start_fingerprint": fingerprint(), "session": a.session or "", "started": now(), "phase": "intake",
        "round": 0, "max_rounds": prof.get("max_repair_rounds", 3), "max_criteria": prof.get("max_criteria", MAX_CRITERIA),
        "progress_tools": channel, "baseline": base,
        "dirty_at_start": dirty, "dirty_state": {f: file_state(f) for f in dirty},
        "profile_hash": digest(PROFILE), "requirements_hash": None, "baseline_checks": None, "plan_ok": False, "evals_hash": None,
        "flows": {"names": flow_names, "hash": flows_digest(flow_names), "done": None},
        "logs": {"names": log_names, "record": None, "skipped": False} if log_names else None,
        "design": {"checked": None, "review": None, "review_requested": False, "answered": None, "fixes": [], "shown": None, "approved": None},
        "tasks": {}, "records": {}, "checks": None, "evals": None, "amendments": [], "waiting": None})
    write_atomic(d / "session", a.session or "")
    write_atomic(ACTIVE, rid)
    request_file(a.session).unlink(missing_ok=True)
    Run().log("start", title=a.title, mode=mode)
    print(f"run {rid} started. Mode {mode}: {MODE_MEANS[mode]}. Files go in .factory/runs/{rid}/")
    if flow_names:
        print(f"Personalised tests in this run: {', '.join(flow_names)}")
    if channel:
        print(f"Progress may be posted with: {', '.join(channel)}")
    print(next_step(Run()))


def cmd_checks(a):
    prof, r = profile(), Run()
    r.check_frozen()
    stay_awake()
    before, results = fingerprint(), []
    for c in prof["checks"]:
        log = r.dir / "logs" / f"check-{re.sub(r'[^A-Za-z0-9]+', '-', c['name'])}.log"
        code, secs = run_cmd(c["run"], c.get("timeout", 600), log)
        ok = code == c.get("expect_exit", 0)
        results.append({"name": c["name"], "run": c["run"], "pass": ok, "exit": code, "seconds": secs})
        print(f"{'PASS' if ok else 'FAIL'}  {c['name']}  ({c['run']}, exit {code}, {secs}s)")
        if not ok:
            print("      " + tail(log).replace("\n", "\n      "))
    if fingerprint() != before:
        results.append({"name": "checks leave the code alone", "run": "-", "pass": False, "exit": "-", "seconds": 0})
        print("FAIL  a check changed source files; use check-only commands in .factory/profile.json")
    res = {"fingerprint": fingerprint(), "at": now(), "results": results}
    if a.baseline:
        bad = [c["name"] for c in results if not c["pass"]]
        if bad and not a.accept_failing and r.mode != "read-only":
            raise Refused("these checks fail before any work: " + ", ".join(bad) + ". Usually the environment is wrong "
                          "(tool version, missing install). Read the output, then ask the user whether to fix it or go on. "
                          "Only if they choose to go on, use `checks --baseline --accept-failing`; those checks then "
                          "can't catch mistakes in this run.")
        r.s["baseline_checks"] = res
        if bad:
            print("Already failing before any work: " + ", ".join(bad) + ". These won't block the run, but report them.")
    else:
        r.s["checks"] = res
        print_slice(r)
    r.save()
    print(f"Code: {res['fingerprint']}")
    if a.baseline and move_note(r):
        print(f"Tell the user in one line, then go on: {move_note(r)}")
    r.log("checks", baseline=a.baseline, failed=[c["name"] for c in results if not c["pass"]])
    if a.baseline or finished_tasks(r):
        print(next_step(r))


def cmd_diff(a):
    """The whole change, new files included. Works with and without git."""
    if a.slice:
        print_slice_diff(Run(), a.names)
        return
    for rel in changed_files():
        if a.names:
            print(rel)
        elif git("ls-files", "-o", "--", rel):
            sys.stdout.write(git("diff", "--no-index", "--", "/dev/null", rel, ok=(0, 1)).decode(errors="replace"))
        else:
            sys.stdout.write(git("diff", "HEAD", "--", rel).decode(errors="replace"))


def broken_checks(r):
    """Checks that fail now and passed before the run started."""
    old = {c["name"] for c in (r.s["baseline_checks"] or {}).get("results", []) if not c["pass"]}
    return [c["name"] for c in (r.s["checks"] or {}).get("results", []) if not c["pass"] and c["name"] not in old]


def finished_tasks(r):
    return bool(r.s["plan_ok"] and r.tasks()) and all(r.status(t["id"]) == "done" for t in r.tasks())


def execute_evals(r, tag, evals=None, often=(), without_model=False):
    """Run the command evals. Those named in `often` run several times, and one that then differs counts as failed.

    One that asks a real AI model counts its own cases, so it runs once. Without the model it is skipped, and the report says so.
    """
    before, results = fingerprint(), []
    for e in r.evals() if evals is None else evals:
        if e.get("type", "command") != "command":
            continue
        asks_model = bool(e.get("real_model"))
        if asks_model and without_model:
            results.append({"id": e["id"], "category": e["category"], "pass": True, "skipped": True, "exit": "-", "seconds": 0})
            continue
        log, passes, runs, longest, shown = r.dir / "logs" / f"eval-{tag}-{e['id']}.log", 0, 0, 0, 0
        while runs < (EVAL_RUNS if e["id"] in often and not asks_model and longest <= SLOW_EVAL_S else 1):
            trial = log if not runs else log.with_suffix(f".{runs + 1}.log")
            code, secs = run_cmd(e["run"].replace("{RUN}", r.rel), e.get("timeout", 300), trial)
            ok, runs, longest = code == e.get("expect_exit", 0), runs + 1, max(longest, secs)
            passes += ok
            if not ok or runs == 1:
                shown = code
            if not ok and trial != log:  # the output of a failure goes where everybody looks for it
                trial.replace(log)
        results.append({"id": e["id"], "category": e["category"], "pass": passes == runs, "runs": runs, "passes": passes,
                        "exit": shown, "seconds": longest,
                        **({"no_model": shown == NO_MODEL, "said": tail(log, 1).strip()[:300]} if asks_model else {})})
    return {"fingerprint": fingerprint(), "at": now(), "results": results, "tree_changed": fingerprint() != before}


def eval_versions(r):
    """Each eval with the files it depends on, as they are now: those its command names, and helpers that no command names."""
    files = eval_digests(r, ())["files"]
    commands = {e["id"]: str(e.get("run", "")) for e in r.evals()}
    named = {name: [eid for eid, command in commands.items() if Path(name).name in command] for name in files}
    return {e["id"]: {"entry": entry_digest(e), "files": {name: value for name, value in files.items() if not named[name] or e["id"] in named[name]}}
            for e in r.evals()}


def not_tried(r, versions):
    """Evals that never ran on finished code in the form they have now: new ones, and corrected ones of any slice."""
    tried = r.s.get("evals_tried")
    tried = tried if isinstance(tried, dict) else {}  # an older engine kept one hash for all
    return [eid for eid, version in versions.items() if eid not in tried or tried[eid]["entry"] != version["entry"]
            or any(version["files"].get(name) != value for name, value in tried[eid]["files"].items())]


def cmd_run_evals(a):
    r = Run()
    if not r.s["plan_ok"]:
        raise Refused("the plan and evals are not accepted yet")
    r.check_frozen()
    stay_awake()
    versions = eval_versions(r)
    if a.without_model:
        r.s["without_model"] = True
    res = execute_evals(r, f"r{r.s['round']}", often=not_tried(r, versions), without_model=r.s.get("without_model", False))
    r.s["evals"], r.s["evals_tried"] = res, versions
    failed = [e["id"] for e in res["results"] if not e["pass"]]
    if failed and res["fingerprint"] == r.s.get("text_fixed"):  # the verdicts were about the text before the correction
        for who in ("verifier", "judge"):
            r.s["records"].pop(who, None)
    r.save()
    print_evals(r)
    r.log("evals", failed=failed)
    if finished_tasks(r):
        print(next_step(r))


def print_evals(r):
    res = r.s["evals"]
    for e in res["results"]:
        chance = f"  passes {e['passes']} of {e['runs']} runs on the same code, so it depends on chance or time" if 0 < e.get("passes", 0) < e.get("runs", 1) else ""
        said = f"  real AI model: {e['said']}" if e.get("said") and e["pass"] else "  not run: no real AI model" if e.get("skipped") else ""
        print(f"{'SKIP' if e.get('skipped') else 'PASS' if e['pass'] else 'FAIL'}  {e['id']}  [{e['category']}]  exit {e['exit']}{chance}{said}")
        if not e["pass"]:
            print("      " + tail(r.dir / "logs" / f"eval-r{r.s['round']}-{e['id']}.log").replace("\n", "\n      "))
    if res["tree_changed"]:
        print("FAIL  an eval changed source files")
    rub = [e["id"] for e in new_evals(r) if e.get("type") == "rubric"]
    print_slice(r)
    if rub:
        print("Rubric evals to grade by reading and running the code: " + ", ".join(rub))
    if r.s.get("text_fixes"):
        print("Sentences corrected without a repair round:\n" + "\n".join(text_fix_lines(r)))
    print(f"Code: {res['fingerprint']}")


def cmd_results(a):
    """What the checks and evals said about the code as it is now, for agents that would otherwise wait for them again."""
    r, fp = Run(), fingerprint()
    for name, command in (("checks", "checks"), ("evals", "run-evals")):
        if (r.s[name] or {}).get("fingerprint") != fp:
            raise Refused(f"the {name} have not run on the code as it is now. Run `factory.py {command}`")
    for c in r.s["checks"]["results"]:
        print(f"{'PASS' if c['pass'] else 'FAIL'}  {c['name']}  ({c['run']}, {c['seconds']}s)")
    print_evals(r)


def criteria(r):
    p = r.dir / "requirements.md"
    return re.findall(r"^\s*[-*]\s*\**(AC\d+)\b", p.read_text(), re.M) if p.exists() else []


def load_design(r):
    design = load(r.dir / "design.json", {})
    if not isinstance(design, dict):
        raise Refused(f"{r.rel}/design.json must be an object")
    return design


def design_problems(design):
    problems = [f"design.json needs `{key}`" for key in ("problem", "recommended", "reason", "contracts", "test_approach")
                if not (isinstance(design.get(key), str) and design[key].strip())]
    for key in ("files", "risks", "review_triggers"):
        if not isinstance(design.get(key), list) or not all(isinstance(item, str) for item in design[key]):
            problems.append(f"design.json needs `{key}` as a list of strings")
        elif key == "review_triggers":
            unknown = [trigger for trigger in design[key] if trigger not in REVIEW_TRIGGERS]
            if unknown:
                problems.append(f"unknown review_triggers {unknown}; use {', '.join(REVIEW_TRIGGERS)}")
    options = design.get("options")
    if not isinstance(options, list) or not options or not all(isinstance(option, dict) for option in options):
        return problems + ["design.json needs `options`, a list of the realistic designs"]
    for option in options:
        tradeoffs = option.get("tradeoffs")
        missing = [key for key in TRADEOFFS if not (isinstance(tradeoffs, dict) and tradeoffs.get(key))]
        if not option.get("name") or not option.get("summary") or missing:
            problems.append(f"option {option.get('name')!r} needs a name, a summary and tradeoffs for {', '.join(TRADEOFFS)}")
        if not filled(option, "fails_when"):
            problems.append(f"option {option.get('name')!r} needs `fails_when`: the most likely way it goes wrong here, with the evidence")
        if option.get("name") != design.get("recommended") and not filled(option, "better_if"):
            problems.append(f"option {option.get('name')!r} needs `better_if`: what would have to be true for it to beat the recommended one")
    if design.get("recommended") not in [option.get("name") for option in options]:
        problems.append("`recommended` must be the name of one of the options")
    if len(options) == 1 and not design.get("single_option_reason"):
        problems.append("with one option, say in `single_option_reason` why no other is realistic")
    return problems


def page_problems(design):
    """Check that the page the user decides on is complete and short enough to be read."""
    page = design.get("page")
    if not isinstance(page, dict) or not filled(page, "builds", "why"):
        return ["design.json needs `page` with `builds` and `why`: the user reads only that before they approve"]
    accepts, decisions, failures = page.get("accepts"), page.get("decisions"), page.get("could_fail")
    if not isinstance(failures, list) or not failures or not all(isinstance(each, dict) and filled(each, "how", "sign") for each in failures):
        return ['`page.could_fail` must be a list with at least one {"how": "how the recommended option could turn out wrong", "sign": "what shows it first, '
                'and what then"}. A choice without a way to fail was not examined']
    if not isinstance(accepts, list) or not all(isinstance(item, str) and item.strip() for item in accepts):
        return ["`page.accepts` must be a list of strings: limits, costs and risks the user accepts by approving"]
    if not isinstance(decisions, list) or not all(isinstance(each, dict) and filled(each, "question", "recommended", "otherwise") for each in decisions):
        return ['`page.decisions` must be a list like {"question": "...", "recommended": "...", "otherwise": "..."}; an empty one is fine']
    parts = design.get("slices") if isinstance(design.get("slices"), list) else []
    options = [option for option in design.get("options") or [] if isinstance(option, dict)] if isinstance(design.get("options"), list) else []
    texts = [page["builds"], page["why"], *accepts, *(each[key] for each in failures for key in ("how", "sign")),
             *(str(option.get("better_if", "")) for option in options if option.get("name") != design.get("recommended")), *(each[key] for each in decisions for key in ("question", "recommended", "otherwise")),
             *(str(part.get(key, "")) for part in parts if isinstance(part, dict) for key in ("title", "goal")),
             *(str(each.get(key, "")) for each in design.get("ai_decisions") or [] if isinstance(each, dict) for key in ("decides", "how", "good_enough"))]
    words = sum(len(text.split()) for text in texts)
    if words > PAGE_WORDS:
        return [f"`page`, `slices` and `ai_decisions` have {words} words together; the limit is {PAGE_WORDS}, because the user reads all of it. Keep what they "
                "have to know or decide, and move the rest to `reason`, `risks` or `contracts`"]
    return []


def fix_answer_problems(r, design):
    """Check what the design says about the changes in fixes.json that it doesn't make as they were written."""
    known, answered, problems = [fix["id"] for fix in r.s["design"].get("fixes", [])], [], []
    for key, needed, example in (("dropped_fixes", ("id", "why", "short"), '{"id": "F1", "why": "...", "short": "one line for the user"}'),
                                 ("corrected_fixes", ("id", "change", "why", "short"), '{"id": "F1", "change": "the corrected text", "why": "...", "short": "one line for the user"}')):
        answers = design.get(key) or []
        if not isinstance(answers, list) or not all(isinstance(answer, dict) and filled(answer, *needed)
                                                    and ("check" not in answer or filled(answer, "check")) for answer in answers):
            problems.append(f"`{key}` must look like [{example}]")
            continue
        problems += [f"`{key}` names {answer['id']}, which is not in fixes.json" for answer in answers if answer["id"] not in known]
        problems += [f"`short` of {answer['id']} has more than {SHORT_WORDS} words. Say only what changes for the user; `why` holds the rest"
                     for answer in answers if len(answer["short"].split()) > SHORT_WORDS]
        answered += [answer["id"] for answer in answers]
    return problems + [f"name {fix} only once in `dropped_fixes` and `corrected_fixes`" for fix in known if answered.count(fix) > 1]


AI_KEYS = {"local": "Tested with a real model on this machine", "paid": "**Tested with a paid model**", "none": "**Not tested with a real model**"}


def ai_problems(design):
    """A scripted model always gives the right answer, so a design says where the judgement of a real one matters and how that is tested."""
    decisions = design.get("ai_decisions")
    if not isinstance(decisions, list):
        return ['design.json needs `ai_decisions`: everything in this change that depends on the judgement of an AI model, such as {"id": "A1", '
                '"decides": "...", "real_model": "local|paid|none", "how": "...", "good_enough": "..."}, or [] if nothing does']
    problems, ids = [], [each.get("id") for each in decisions if isinstance(each, dict)]
    for each in decisions:
        if not isinstance(each, dict) or not filled(each, "id", "decides", "how") or not re.fullmatch(r"A\d+", each["id"]) \
                or each.get("real_model") not in AI_KEYS or (each["real_model"] != "none" and not filled(each, "good_enough")):
            problems.append("each entry of `ai_decisions` needs `id` (A1, A2, ...), `decides`, `real_model` (local, paid or none), `how`, and "
                            "`good_enough` unless it is none")
    return problems[:1] + (["the ids in `ai_decisions` must be unique"] if len(set(map(str, ids))) != len(ids) else [])


def ai_decisions(r):
    return load_design(r).get("ai_decisions") or []


def ai_eval_problems(r, evals):
    """Check that a real model is asked where the approved design says so, about ordinary cases too."""
    problems, tested = [], {each["id"] for each in ai_decisions(r) if each["real_model"] != "none"}
    for e in evals:
        if not e.get("real_model"):
            if tested.intersection(e.get("covers", [])):
                problems.append(f"eval {e.get('id')} covers an AI decision, so it must ask a real model: set `real_model` to true")
            continue
        cases = e.get("cases") if isinstance(e.get("cases"), dict) else {}
        if e.get("type", "command") != "command" or not tested.intersection(e.get("covers", [])):
            problems.append(f"eval {e.get('id')} asks a real model. It must be a command, and cover an entry of `ai_decisions` that is tested")
        if any(type(cases.get(kind)) is not int or cases[kind] < MIN_AI_CASES for kind in ("catch", "ordinary")):
            problems.append(f"eval {e.get('id')} needs `cases` with at least {MIN_AI_CASES} each: {{\"catch\": cases where the model must act, "
                            "\"ordinary\": cases where it must not}")
    return problems


def ai_untested_plan(r):
    """AI decisions that the design wants tested with a real model and no eval covers yet."""
    covered = {name for e in r.evals() for name in e.get("covers", [])}
    return [each for each in ai_decisions(r) if each["real_model"] != "none" and each["id"] not in covered]


def ai_results(r):
    """Each AI decision with what a real model did in the last run of the evals, or None if none was asked."""
    results = {e["id"]: e for e in r.s.get("past_results", []) + (r.s["evals"] or {}).get("results", [])}
    for each in ai_decisions(r):
        ran = [results[e["id"]] for e in r.evals() if each["id"] in e.get("covers", []) and e["id"] in results]
        asked = [result for result in ran if not result.get("skipped")]
        yield each, asked or None


def ai_untested(r):
    return [each for each, results in ai_results(r) if not results]


def ai_report(r):
    lines = []
    for each, results in ai_results(r):
        found = "; ".join(f"{result['id']} {'pass' if result['pass'] else 'FAIL'}: {result.get('said', '')}" for result in results or [])
        lines.append(f"- {each['decides'].rstrip('.')}: " + (f"{each['how']} {found}" if results else f"**not tested with a real model.** {each['how']}"))
    return ["", "## Decided by an AI model", ""] + lines if lines else []


def filled(record, *keys):
    return all(isinstance(record.get(key), str) and record[key].strip() for key in keys)


def slice_problems(r, design):
    """Check that a large request is cut into parts that are small enough to verify, and that nothing is left out."""
    known, limit = criteria(r), r.s.get("max_criteria")
    parts = design.get("slices") or []
    if not parts:
        if limit and len(known) > limit and not filled(design, "one_slice_reason"):
            return [f"{len(known)} criteria are too many to build and verify in one go; the limit is {limit}. Cut them into `slices`. "
                    "Only if the user insists on one piece, say so in `one_slice_reason`"]
        return []
    if not isinstance(parts, list) or len(parts) < 2 or not all(
            isinstance(part, dict) and filled(part, "id", "title", "goal") and re.fullmatch(r"[A-Za-z0-9_-]+", part["id"])
            and isinstance(part.get("covers"), list) and part["covers"] for part in parts):
        return ['`slices` must be a list of two or more like {"id": "S1", "title": "...", "goal": "what works after it", "covers": ["AC1"]}']
    problems, covered = [], [ac for part in parts for ac in part["covers"]]
    for what, wrong in (("name the same id twice", {part["id"] for part in parts if [other["id"] for other in parts].count(part["id"]) > 1}),
                        ("cover a criterion twice", {str(ac) for ac in covered if covered.count(ac) > 1}),
                        ("name unknown criteria", {str(ac) for ac in covered if ac not in known}),
                        ("leave out", {ac for ac in known if ac not in covered})):
        if wrong:
            problems.append(f"the slices {what}: {', '.join(sorted(wrong))}")
    problems += [f"slice {part['id']} has {len(part['covers'])} criteria; the limit is {limit}" for part in parts if limit and len(part["covers"]) > limit]
    done = [part for part in r.s.get("slices") or [] if part["id"] in r.s.get("slices_done", [])]
    if [(part["id"], part["covers"]) for part in parts[:len(done)]] != [(part["id"], part["covers"]) for part in done]:
        problems.append(f"these slices are built and must stay first and as they are: {', '.join(part['id'] for part in done)}")
    return problems


def size_note(r):
    """Tell the user early that a request is large, while making it smaller costs nothing."""
    number, limit = len(criteria(r)), r.s.get("max_criteria")
    if not limit or number <= limit or (r.dir / "design.json").exists():
        return ""
    return (f". The request has {number} criteria, more than {limit}. Tell the user now that the design will cut it into slices, which are "
            "built, verified and graded one after another, and that they can also make the request smaller")


def approval_question(r):
    """The exact words the approval hook looks for, tied to this version of the design."""
    return f"Approve this design? [design {r.design_hash()}]"


def design_text(design):
    """The whole design as text. Two versions of it can be compared line by line, which design.json can't."""
    lines = [design["problem"], "", "## Options"]
    for option in design["options"]:
        lines += ["", f"### {option['name']}" + (" (recommended)" if option["name"] == design["recommended"] else ""),
                  "", option["summary"], ""]
        lines += [f"- **{key.replace('_', ' ').capitalize()}:** {value}" for key, value in option["tradeoffs"].items()]
        lines += [f"- **{label}:** {option[key]}" for key, label in (("fails_when", "Fails when"), ("better_if", "Better if")) if option.get(key)]
    if len(design["options"]) == 1:
        lines += ["", f"Only one realistic option: {design['single_option_reason']}"]
    lines += ["", "## Why this one", "", design["reason"]]
    if design.get("slices"):
        lines += ["", "## Slices", ""]
        lines += [f"- **{part['id']}, {part['title']}:** {part['goal']} ({len(part['covers'])} criteria: {', '.join(part['covers'])})"
                  for part in design["slices"]]
    lines += ["", "## Shared interfaces", "", design["contracts"],
              "", "## Files", ""] + [f"- `{path}`" for path in design["files"]]
    lines += ["", "## Risks", ""] + ([f"- {risk}" for risk in design["risks"]] or ["None named"])
    return lines + ["", "## How it will be tested", "", design["test_approach"]]


def correction_text(fix):
    return f" **Corrected by the orchestrator**, because: {fix['why']} The principal engineer wrote: {fix['asked']}" if "asked" in fix else ""


def page_text(design):
    """The part of the page that the orchestrator writes for the user: what they get, what they accept, what they decide."""
    page = design["page"]
    others = [option for option in design["options"] if option["name"] != design["recommended"]]
    lines = [page["builds"], "", f"## Recommended: {design['recommended']}", "", page["why"]]
    lines += ["", "## How this could fail", ""] + [f"- {each['how']} First sign: {each['sign']}" for each in page["could_fail"]]
    lines += ["", "## When another option would be better", ""] + [f"- **{option['name']}:** {option['better_if']}" for option in others] if others else []
    lines += ["", "## What you accept", ""] + ([f"- {item}" for item in page["accepts"]] or ["The design names nothing."])
    if design.get("ai_decisions"):
        lines += ["", "## What an AI model decides", ""]
        lines += [f"- **{each['decides']}** {AI_KEYS[each['real_model']]}: {each['how']}"
                  + (f" Good enough: {each['good_enough']}" if each.get("good_enough") else "") for each in design["ai_decisions"]]
    lines += ["", "## For you to decide", ""]
    lines += [f"- **{each['question']}** Recommended: {each['recommended']} Otherwise: {each['otherwise']}" for each in page["decisions"]] \
        or ["The design names nothing."]
    if design.get("slices"):
        lines += ["", "## Slices", "", "Built, verified and graded one after another. After each one you can stop with what works.", ""]
        lines += [f"- **{part['id']}, {part['title']}:** {part['goal']} ({len(part['covers'])} criteria)" for part in design["slices"]]
    elif design.get("one_slice_reason"):
        lines += ["", f"**All criteria are built in one go**, although there are more than the usual limit: {design['one_slice_reason']}"]
    return lines


def review_text(r, design):
    """What the user should know about the principal engineer's opinion of exactly this version. Changes that were made as
    asked are only counted here; where the two agents disagree, the user reads both."""
    state, review, folder = r.s["design"], r.design_review(), (r.past_reviews() or [None])[-1]
    if not state["review"]:
        lines = ["Not run: nothing in the design called for it. You can ask for one."]
    elif review and review["verdict"] == "PASS":
        lines = ["Passed."]
    elif review and review["verdict"] == "FAIL":
        report = (r.dir / "design-review" / "report.md").read_text(encoding="utf-8")
        lines = ["**Not settled. The principal engineer still disagrees, so this is your decision:**", "",
                 re.sub(r"^Design:.*\n?", "", report, flags=re.M).strip()]
    elif r.changes_made():
        lines = ["Passed with changes, which are in this version."]
    elif review:
        lines = ["Passed with changes, but **they are not in this version yet.**"]
    else:
        lines = [f"**This version has not been reviewed.** The verdict on an earlier version was {state['review']['verdict']}"
                 + (f"; its report is {folder.relative_to(ROOT).as_posix()}/report.md" if folder else "")
                 + ". Choose `Principal engineer review` to have the changes since then reviewed."]
    fixes, dropped = r.fixes(), design.get("dropped_fixes") or []
    if fixes:
        lines += ["", f"Changes they asked for: {len(fixes)}. Each gets its own test."]
    if any("asked" in fix for fix in fixes):
        lines += ["", "**Made in another way than they asked:**", ""] + [f"- **{fix['id']}:** {short(fix)}" for fix in fixes if "asked" in fix]
    if dropped:
        lines += ["", "**Asked for, but not done:**", ""] + [f"- **{drop['id']}:** {short(drop)}" for drop in dropped]
    question = state["review"] and state["review"].get("for_user")
    if question and state["review"]["requirements"] == digest(r.dir / "requirements.md"):
        lines += ["", "**The principal engineer leaves this to you:**", "", question]
    return lines


def short(answer):
    """The orchestrator's line for the page. A design from an older engine has only the full reason."""
    words = (answer.get("short") or answer["why"]).split()
    return " ".join(words[:SHORT_WORDS]) + ("" if len(words) <= SHORT_WORDS else " ...")


def fix_text(fix):
    return f"- **{fix['id']}:** {fix['problem']} Change: {fix['change']} Test: {fix['check']}" + correction_text(fix)


def design_page(r):
    """The one page that the user decides on. It names the file with everything else that they approve with it."""
    design = load_design(r)
    lines = [f"# Design: {r.s['title']}", "", *page_text(design), "", "## Principal engineer review", "", *review_text(r, design)]
    cost = " ".join(filter(None, (cost_so_far(r)[0], move_note(r))))
    lines += ["", "## Cost so far", "", cost] if cost else []
    lines += ["", "## Your decision", "", f"To approve this version, choose Approve when asked, or type `{tool.WORDS['command']} approve`. "
              "That accepts the recommended answers above. To change something, say what should be different.", "",
              f"Interfaces, files, risks, tests and the compared options are in {r.rel}/design-details.md. You approve them too."]
    return "\n".join(lines) + "\n"


def design_details(r):
    """Everything the page leaves out, for whoever wants to check it."""
    design = load_design(r)
    lines = [f"# Design details: {r.s['title']}", "", "The page to decide on is design.md.", "", *design_text(design)]
    if design["review_triggers"]:
        lines += ["", "## Why it was reviewed", ""] + [f"- {REVIEW_TRIGGERS[trigger]}" for trigger in design["review_triggers"]]
    if r.fixes():
        lines += ["", "## Changes the principal engineer asked for", ""] + [fix_text(fix) for fix in r.fixes()]
    if design.get("dropped_fixes"):
        lines += ["", "## Asked for, but not done", ""]
        lines += [f"- **{fix['id']}:** {fix['problem']} Not done, because: {drop['why']}" for drop in design["dropped_fixes"]
                  for fix in r.s["design"]["fixes"] if fix["id"] == drop["id"]]
    return "\n".join(lines) + "\n"


def only_makes_changes(r):
    """Whether the orchestrator is still putting in the changes of the last review as they were written, with nothing
    new from the user since. A corrected change is new to the principal engineer, unless that review already saw it."""
    state, review = r.s["design"], r.s["design"]["review"]
    if not review or review["verdict"] != "CHANGES" or review["requirements"] != digest(r.dir / "requirements.md"):
        return False
    seen = load(r.past_reviews()[-1] / "design.json").get("corrected_fixes") or []
    if any(correction not in seen for correction in load_design(r).get("corrected_fixes") or []):
        return False
    corrects_itself = state["checked"] == state.get("answered") and state["shown"] != state["checked"]
    return state["checked"] == review["design"] or corrects_itself


def cmd_design_ok(a):
    r = Run()
    r.check_builds()
    problems = design_problems(load_design(r))
    problems += ai_problems(load_design(r)) + page_problems(load_design(r)) + fix_answer_problems(r, load_design(r)) + slice_problems(r, load_design(r))
    if not criteria(r):
        problems.append("requirements.md has no acceptance criteria yet")
    review = r.design_review()
    if review and review["verdict"] != "PASS":
        problems.append("the design is the same as before the review. Make the changes. If one is wrong, name it in `corrected_fixes` "
                        "or `dropped_fixes` with the reason; for a FAIL, give the reason in `reason`")
    if problems:
        raise Refused("design rejected:\n  - " + "\n  - ".join(problems))
    state = r.s["design"]
    if only_makes_changes(r):
        state["answered"] = r.design_hash()
    state["checked"] = r.design_hash()
    r.save()
    r.log("design_ok", design=state["checked"], triggers=load_design(r)["review_triggers"])
    print(f"design accepted for approval: {state['checked']}")


def cmd_design(a):
    r = Run()
    if not r.design_checked():
        raise Refused("there is no checked design yet. Run `factory.py next`.")
    if page_problems(load_design(r)):  # a design from an older engine
        raise Refused(f"the design has no page for the user yet. Launch {AGENT}orchestrator to add `page` to design.json and run `design-ok`")
    page = design_page(r)
    write_atomic(r.dir / "design.md", page)
    write_atomic(r.dir / "design-details.md", design_details(r))
    r.s["design"]["shown"] = r.design_hash()
    r.save()
    print(page)
    print(f"Also in {r.rel}/design.md")


def whole_text(design):
    return (page_text(design) if design.get("page") else []) + ["", *design_text(design)]


def cmd_design_changes(a):
    """For the second review: the design as it was reviewed last, against the design now."""
    r = Run()
    if not r.past_reviews():
        print("This design has not been reviewed before. Review all of it.")
        return
    folder = r.past_reviews()[-1]
    shown = folder.relative_to(ROOT).as_posix()
    print(f"Verdict of the last review: {r.s['design']['review']['verdict']}. Its report: {shown}/report.md")
    for name, before, after in (
            ("requirements.md", *(path.read_text(encoding="utf-8").splitlines() for path in (folder / "requirements.md", r.dir / "requirements.md"))),
            ("design.json as text", *("\n".join(whole_text(design)).splitlines() for design in (load(folder / "design.json"), load_design(r))))):
        diff = list(difflib.unified_diff(before, after, "reviewed", "now", lineterm="", n=2))
        print(f"\n## {name}\n\n" + ("\n".join(diff) or "Not changed."))
    answers = [f"- {fix['id']}: {fix['change']}{correction_text(fix)}" for fix in r.fixes() if "asked" in fix]
    answers += [f"- {drop['id']}: dropped, because: {drop['why']}" for drop in load_design(r).get("dropped_fixes") or []]
    if answers:
        print("\n## Changes from fixes.json that were not made as written\n\n" + "\n".join(answers))


def cmd_request_review(a):
    r = Run()
    r.s["design"]["review_requested"] = True
    r.save()
    print(next_step(r))


def read_fixes(r):
    """The changes in the principal engineer's fixes.json, checked, or an empty list without the file."""
    path = r.dir / "design-review" / "fixes.json"
    data = load(path, {"fixes": []})
    fixes = data.get("fixes") if isinstance(data, dict) else None
    if not isinstance(fixes, list) or not all(isinstance(fix, dict) and filled(fix, "problem", "change", "check") for fix in fixes):
        raise Refused(f'{path.relative_to(ROOT).as_posix()} must look like {{"fixes": [{{"problem": "...", "change": "the exact new text or '
                      'rule", "check": "what a test must show"}]}')
    return [{key: fix[key].strip() for key in ("problem", "change", "check")} for fix in fixes]


def record_design_review(r, verdict, because):
    if not r.design_checked():
        raise Refused(f"the design is not checked yet; {AGENT}orchestrator runs `design-ok` first")
    design, state = r.design_hash(), r.s["design"]
    require_current_report(r, "design-review", "Design", design)
    fixes = read_fixes(r)
    if verdict == "CHANGES" and not fixes:
        raise Refused(f"CHANGES needs {r.rel}/design-review/fixes.json with each change. Without a change, record PASS")
    if verdict == "PASS" and fixes:
        raise Refused("PASS refused, because fixes.json asks for changes. Record CHANGES, or remove the file and keep the points as notes")
    if verdict == "FAIL" and because not in FAIL_REASONS:
        raise Refused("FAIL needs a reason: " + " or ".join(f"`--because {name}` ({meaning})" for name, meaning in FAIL_REASONS.items())
                      + ". If you can write down what to change, decide it: put each change in fixes.json and record CHANGES")
    if verdict == "CHANGES":
        known = state.setdefault("fixes", [])
        known += [{"id": f"F{number}", **fix} for number, fix in enumerate(fixes, len(known) + 1)]
        save(r.dir / "fixes.json", {"fixes": known})
    keep_review(r)
    state["review"] = {"design": design, "requirements": digest(r.dir / "requirements.md"), "verdict": verdict, "at": now(),
                       "for_user": report_section(r.dir / "design-review" / "report.md", "For your decision")}
    state["review_requested"] = False
    r.save()
    r.log("verdict", who="design-review", verdict=verdict, design=design, **({"because": because} if verdict == "FAIL" else {}))
    print(f"design review: {verdict} recorded for design {design}")


def report_section(path, title):
    """The text under a heading of a report, without the heading, or an empty string."""
    lines, level, found = path.read_text(encoding="utf-8").splitlines(), 0, []
    for line in lines:
        heading = re.match(r"(#+)\s*(.*?)\s*$", line)
        if level and heading and len(heading.group(1)) <= level:
            break
        if level:
            found.append(line)
        elif heading and heading.group(2).lower() == title.lower():
            level = len(heading.group(1))
    return "\n".join(found).strip()


def keep_review(r):
    """Keep the reviewed version and its report, for the next review to compare with."""
    folder = r.dir / "reviews" / str(len(r.past_reviews()) + 1)
    folder.mkdir(parents=True)
    for path in (r.dir / "design.json", r.dir / "requirements.md", r.dir / "design-review" / "report.md"):
        shutil.copyfile(path, folder / path.name)
    asked = r.dir / "design-review" / "fixes.json"
    if asked.exists():  # moved, so that the next review can't record these again
        asked.replace(folder / asked.name)


def approve_design(r, typed=False):
    """Called by hooks only, on the user's own answer. Returns what to tell the main session.

    A click answers a question that names the version. Typed words don't, so they count only for the
    version that was shown last.
    """
    if r.design_approved():
        return "This design is already approved.\n" + next_step(r)
    if not r.design_checked():
        return "The design changed or is not finished, so there is nothing to approve yet. Run `factory.py next`."
    if r.design_review_due():
        return "The principal engineer has not reviewed this design yet, so it can't be approved. Run `factory.py next`."
    if (r.design_review() or {}).get("verdict") == "CHANGES":
        return "The principal engineer's changes are not in this design yet, so it can't be approved. Run `factory.py next`."
    if typed and r.s["design"].get("shown") != r.design_hash():
        return ("NOT approved: this version of the design has not been shown to the user yet. Run `factory.py design`, show them "
                "that page and ask again.")
    r.s["design"]["approved"], r.s["waiting"] = r.design_hash(), None
    r.s["slices"] = load_design(r).get("slices") or []
    r.save()
    r.log("design_approved", design=r.design_hash())
    return f"The user approved design {r.design_hash()}. It is recorded.\n{next_step(r)}"


def eval_problems(e):
    """Check the fields the command runner and rubric grader will use."""
    kind = e.get("type", "command")
    label = f"eval {e.get('id')}"
    if kind not in ("command", "rubric"):
        yield f"{label}: type must be command or rubric"
        return
    field = "run" if kind == "command" else "question"
    text = e.get(field)
    if not isinstance(text, str) or not text.strip() or "\0" in text:
        yield f"{label}: {field} must be a nonblank string without null bytes"
    if kind == "command":
        timeout = e.get("timeout", 1)
        if isinstance(timeout, bool) or not 0 < timeout <= sys.float_info.max:
            yield f"{label}: timeout must be a positive, finite number of seconds"
        if type(e.get("expect_exit", 0)) is not int:
            yield f"{label}: expect_exit must be an integer"


def size_problems(r, acs, tasks, evals):
    """Check that a plan tests enough and that no worker gets too much. Finished tasks and frozen evals are past changing."""
    problems, wanted = [], (len(acs) + 1) // 2
    if not r.s["evals_hash"] and len(evals) < wanted:
        problems.append(f"{len(evals)} evals are too few for {len(acs)} criteria; write at least {wanted}, so that a failure shows what is wrong")
    for t in tasks:
        if r.status(t.get("id")) == "todo" and len(t.get("covers", [])) > MAX_TASK_CRITERIA and not filled(t, "why_large"):
            problems.append(f"task {t.get('id')} covers {len(t['covers'])} criteria, more than {MAX_TASK_CRITERIA}. Split it, or say in `why_large` "
                            "why one worker should do all of it")
    return problems


def waves(tasks, cap):
    """How many of the open tasks would run at the same time, wave by wave, if all took equally long."""
    sizes, done, left = [], set(), list(tasks)
    known = {t["id"] for t in tasks}
    while left:
        now_ = []
        for t in left:
            if len(now_) < cap and all(d in done or d not in known for d in t.get("depends_on", [])) and not any(overlap(t["files"], o["files"]) for o in now_):
                now_.append(t)
        if not now_:
            break
        sizes.append(len(now_))
        done |= {t["id"] for t in now_}
        left = [t for t in left if t["id"] not in done]
    return sizes


def cmd_plan_ok(a):
    r, errs = Run(), []
    r.check_builds()
    r.check_design_approved()
    acs, tasks, evals, fresh = r.criteria_now(), r.tasks(), r.evals(), new_evals(r)
    if not acs:
        errs.append("requirements.md needs acceptance criteria written as `- AC1: ...`")
    if not tasks:
        errs.append("plan.json needs {\"tasks\": [...]}")
    if not evals:
        errs.append("evals.json needs {\"evals\": [...]}")
    ids = [t.get("id") for t in tasks]
    if len(ids) != len(set(ids)):
        errs.append("task ids must be unique")
    for t in tasks:
        miss = [k for k in ("id", "title", "goal", "files", "done_when") if not t.get(k)]
        if miss:
            errs.append(f"task {t.get('id')}: missing {', '.join(miss)}")
            continue
        for g in t["files"]:
            if g.startswith("/") or ".." in g.split("/") or excluded(g.rstrip("/*"), bookkeeping()) or g in ("*", "**", "**/*"):
                errs.append(f"task {t['id']}: files entry {g!r} must be a specific path inside the repo, not factory files")
        for dep in t.get("depends_on", []):
            if dep not in ids:
                errs.append(f"task {t['id']}: unknown dependency {dep}")
    done, left = set(), [t for t in tasks if t.get("id")]
    while left:
        ready = [t for t in left if set(t.get("depends_on", [])) <= done]
        if not ready:
            errs.append("task dependencies form a cycle: " + ", ".join(str(t["id"]) for t in left))
            break
        done |= {t["id"] for t in ready}
        left = [t for t in left if t not in ready]
    eids = [e.get("id") for e in evals]
    if len(eids) != len(set(eids)):
        errs.append("eval ids must be unique")
    for e in evals:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", str(e.get("id", ""))):
            errs.append(f"eval id {e.get('id')!r}: use letters, digits, - and _")
        if e.get("category") not in CATEGORIES:
            errs.append(f"eval {e.get('id')}: category must be one of {', '.join(CATEGORIES)}")
        errs.extend(eval_problems(e))
    for c in CATEGORIES:
        if not any(e.get("category") == c and e.get("type", "command") == "command" for e in fresh):
            errs.append(f"no command eval in category {c}")
    for ac in acs:
        if not any(ac in e.get("covers", []) for e in evals):
            errs.append(f"{ac} is not covered by any eval")
        if not any(ac in t.get("covers", []) for t in tasks):
            errs.append(f"{ac} is not covered by any task")
    errs += size_problems(r, acs, tasks, fresh) + ai_eval_problems(r, fresh)
    if r.slice():
        errs += slice_plan_problems(r, tasks, evals)
    untested = untested_fixes(r)
    if not r.slices_left():
        for fix in untested:
            errs.append(f"{fix['id']} in fixes.json is not covered by any eval. Add one that shows: {fix['check']}"
                        + (" The evals are frozen, so put it on record with `amend-evals`." if r.s["evals_hash"] else ""))
        errs += [f"{each['id']} in `ai_decisions` is not covered by any eval with `real_model`: {each['decides']}" for each in ai_untested_plan(r)]
    if errs:
        raise Refused("plan rejected:\n  - " + "\n  - ".join(errs))
    if r.s["evals_hash"]:
        r.check_frozen()
        if all(r.status(t["id"]) == "done" for t in tasks):
            raise Refused("this is a repair round: add at least one new task to plan.json for the findings")
    else:
        res = execute_evals(r, "before", fresh)
        passing = [e["id"] for e in res["results"] if e["pass"]]
        silent = [e["id"] for e in res["results"] if e.get("no_model")]
        if silent:
            raise Refused(f"the real AI model doesn't answer ({', '.join(silent)}, output in {r.rel}/logs/). Start it if it is on this machine and "
                          "try again. If you can't, stop and report that; the user has to start it or approve a design without it")
        if res["tree_changed"]:
            raise Refused("an eval changed source files; evals must leave the repo as they found it")
        if len(passing) == len(res["results"]) and not r.plan().get("behavior_preserving"):
            raise Refused("every eval already passes before any code is written, so they can't show that the "
                          "work was done. Fix them, or for a pure refactor set \"behavior_preserving\": \"why\" in plan.json.")
        r.s["evals_before"] = r.s.get("evals_before", []) + res["results"]
        r.s["evals_hash"] = r.evals_hash()
        r.s["requirements_hash"] = digest(r.dir / "requirements.md")
        r.s["eval_ids"], r.s["eval_entries"] = eids, {e["id"]: entry_digest(e) for e in evals}
        keep_evals(r)
        print(f"evals frozen. Passing before the work (they guard existing behavior): {', '.join(passing) or 'none'}")
    r.s["plan_ok"], r.s["phase"] = True, "build"
    r.save()
    r.log("plan_ok", tasks=ids)
    print(f"plan accepted: {len(tasks)} tasks, {len(evals)} evals")
    sizes = waves([t for t in tasks if r.status(t["id"]) == "todo"], profile().get("max_parallel_workers", 3))
    if len(sizes) > 2:
        print(f"Tasks at the same time, wave by wave: {', '.join(map(str, sizes))}")
    if untested and r.slices_left():
        print("Changes from fixes.json that a later slice must still test: " + ", ".join(fix["id"] for fix in untested))
    if ai_untested_plan(r):
        print("AI decisions that a later slice must still test with a real model: " + ", ".join(each["id"] for each in ai_untested_plan(r)))
    claim_wave(r)


def new_evals(r):
    """The evals of the slice being built. Those of earlier slices still run every time, but are not graded again."""
    past = (r.s.get("past_evals") or {}).get("evals", {})
    return [e for e in r.evals() if e.get("id") not in past]


def untested_fixes(r):
    return [fix for fix in r.fixes() if not any(fix["id"] in e.get("covers", []) for e in r.evals())]


def entry_digest(e):
    return hashlib.sha256(json.dumps(e, sort_keys=True).encode()).hexdigest()


def eval_digests(r, ids):
    """What the evals of finished slices looked like, with every file they had."""
    folder = r.dir / "evals"
    files = [path for path in folder.rglob("*") if path.is_file() and "__pycache__" not in path.parts] if folder.is_dir() else []
    return {"evals": {e["id"]: entry_digest(e) for e in r.evals() if e.get("id") in ids},
            "files": {path.relative_to(folder).as_posix(): digest(path) for path in files}}


def slice_plan_problems(r, tasks, evals):
    part, problems = r.slice(), []
    later = {ac: other["id"] for other in r.slices_left() for ac in other["covers"]}
    for kind, records in (("task", tasks), ("eval", evals)):
        for record in records:
            for ac in filter(later.get, record.get("covers", [])):
                problems.append(f"{kind} {record.get('id')} covers {ac}, which belongs to slice {later[ac]}. Plan only {part['id']} now")
    contracts = r.plan().get("contracts")
    if not isinstance(contracts, dict) or not filled(contracts, part["id"]):
        problems.append(f'plan.json needs `contracts`: {{"{part["id"]}": "exact signatures, types, routes or schemas of this slice, or none"}}')
    past = r.s.get("past_evals")
    if past and not r.s["evals_hash"]:
        now_, names = eval_digests(r, past["evals"]), (("evals", "eval"), ("files", "eval file"))
        for key, name in names:
            problems += [f"{name} {item} of an earlier slice changed or is gone. Restore it" for item in past[key] if now_[key].get(item) != past[key][item]]
    return problems


def keep_evals(r):
    """Keep every frozen version of the evals, so that anybody can see what a correction changed."""
    folder = r.dir / "evals-history" / str(len(list((r.dir / "evals-history").glob("[0-9]*"))) + 1)
    folder.mkdir(parents=True)
    shutil.copyfile(r.dir / "evals.json", folder / "evals.json")
    if (r.dir / "evals").is_dir():
        shutil.copytree(r.dir / "evals", folder / "evals", ignore=shutil.ignore_patterns("__pycache__"))


def cmd_eval_changes(a):
    """What the last correction changed in the evals."""
    r = Run()
    versions = sorted((r.dir / "evals-history").glob("[0-9]*"), key=lambda folder: int(folder.name))
    if len(versions) < 2:
        print("The evals were not corrected in this run.")
        return
    print(f"Reason: {r.s['amendments'][-1]['reason']}")
    before, after = ({path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8", errors="replace").splitlines()
                      for path in sorted(folder.rglob("*")) if path.is_file()} for folder in versions[-2:])
    for name in sorted({*before, *after}):
        print("\n".join(difflib.unified_diff(before.get(name, []), after.get(name, []), f"before/{name}", f"now/{name}", lineterm="")), end="")
        if before.get(name) != after.get(name):
            print()


def cmd_amend(a):
    r = Run()
    if not r.s["evals_hash"]:
        raise Refused("evals are not frozen yet; just edit them")
    gone = set(r.s["eval_ids"]) - {e["id"] for e in r.evals()}
    if gone:
        raise Refused(f"evals can be corrected but not removed: {', '.join(sorted(gone))}")
    if r.evals_hash() == r.s["evals_hash"]:
        raise Refused("the evals are the same as before; correct them first")
    faulty = r.s.pop("faulty_evals", None)
    if faulty:
        others = [e["id"] for e in r.evals() if e["id"] in r.s["eval_ids"] and e["id"] not in faulty["ids"]
                  and r.s.get("eval_entries", {}).get(e["id"], entry_digest(e)) != entry_digest(e)]
        if others:
            raise Refused(f"only {', '.join(faulty['ids'])} may change in evals.json now; restore {', '.join(others)}")
    r.s["evals_hash"], r.s["evals"] = r.evals_hash(), None
    r.s["eval_ids"], r.s["eval_entries"] = [e["id"] for e in r.evals()], {e["id"]: entry_digest(e) for e in r.evals()}
    r.s["records"].pop("judge", None)
    keep_evals(r)
    if r.s.get("past_evals"):
        r.s["past_evals"] = eval_digests(r, r.s["past_evals"]["evals"])
    r.s["amendments"].append({"at": now(), "round": r.s["round"], "reason": a.reason})
    r.save()
    r.log("amend_evals", reason=a.reason)
    print("evals re-frozen; the change will be shown to the user in the report")
    print(next_step(r))


def claim_wave(r):
    """Mark the next tasks that can run in parallel as in progress. Returns them."""
    picked, cap = [], profile().get("max_parallel_workers", 3)
    for t in r.tasks():
        if r.status(t["id"]) != "todo" or len(picked) >= cap:
            continue
        if any(r.status(d) != "done" for d in t.get("depends_on", [])):
            continue
        if any(overlap(t["files"], p["files"]) for p in picked):
            continue
        picked.append(t)
    for t in picked:
        r.s["tasks"][t["id"]] = "in_progress"
    if picked:
        r.save()
        r.log("wave", tasks=[t["id"] for t in picked])
    return picked


def cmd_wave(a):
    r = Run()
    r.check_builds()
    if not r.s["plan_ok"]:
        raise Refused("the plan is not accepted yet")
    r.check_design_approved()
    if not r.in_progress() and not claim_wave(r):
        raise Refused("no task is ready")
    print(next_step(r))


def cmd_task_done(a):
    r = Run()
    for tid in a.ids:
        if r.status(tid) != "in_progress":
            raise Refused(f"{tid} is {r.status(tid)}, not in progress")
    for tid in a.ids:
        r.s["tasks"][tid] = "done"
    if not r.in_progress():
        stray = r.unowned_changes()
        if stray:
            r.log("stray_files", files=stray)
            print("Files changed that no task owns. The verifier can't pass the run until a repair task owns "
                  "or restores them: " + ", ".join(stray))
    r.save()
    if not r.in_progress():
        claim_wave(r)
    print(next_step(r))


def cmd_record(a):
    r = Run()
    if a.who == "design-review":
        record_design_review(r, a.verdict, a.because)
        return
    if a.who == "logs":
        record_logs(r, a.verdict)
        return
    fp, rep = fingerprint(), r.dir / a.who
    if a.who == "memory":
        check_memory(r)
        r.s["records"]["memory"] = {"verdict": "DONE", "fingerprint": fp, "round": r.s["round"], "at": now()}
        r.save()
        print("memory recorded")
        return
    r.check_untouched()
    r.check_frozen()
    require_current_report(r, a.who, "Code", fp)
    if r.mode == "read-only":
        if a.who != "verifier" or a.verdict != "PASS":
            raise Refused("a read-only run ends with `record verifier PASS` once the report answers every criterion, "
                          "or says why one can't be answered.")
        r.check_unchanged()
        r.check_flows()
    elif a.verdict == "PASS":
        r.check_design_approved()
        if a.who == "verifier":
            stray = r.unowned_changes()
            if stray:
                raise Refused("PASS refused, no task owns these changed files: " + ", ".join(stray) + ". Record FAIL "
                              "and name them, so a repair task takes them on or restores them.")
            if not r.s["checks"] or r.s["checks"]["fingerprint"] != fp:
                raise Refused("run `factory.py checks` on the current code first")
            if broken_checks(r):
                raise Refused("PASS refused, these checks fail: " + ", ".join(broken_checks(r)))
            r.check_flows()
            check_failing_evals(r, fp, a.faulty_evals)
        else:
            judge_gate(r, fp)
    fixes = read_text_fixes(r, a.who) if a.verdict == "PASS" or a.faulty_evals else []
    if a.faulty_evals:
        name_faulty_evals(r, a, fp)
    if fixes:
        fp = correct_text(r, a.who, fixes)
    written = rep / "text-fixes.json"
    if written.exists():  # kept, but out of the way of the next agent
        written.replace(rep / f"text-fixes-round{r.s['round']}.json")
    text = (rep / "report.md").read_text()
    (rep / f"report-round{r.s['round']}.md").write_text(text)
    r.s["records"][a.who] = {"verdict": a.verdict, "fingerprint": fp, "round": r.s["round"], "at": now()}
    r.save()
    if a.lesson:
        r.log("lesson", who=a.who, text=a.lesson)
    r.log("verdict", who=a.who, verdict=a.verdict, round=r.s["round"])
    print(f"{a.who}: {a.verdict} recorded for code {fp}")
    if fixes:
        print(f"Corrected {len(fixes)} sentences in documents. The checks and evals run once more; no repair round is used.")


def read_text_fixes(r, who):
    """The wrong sentences in documents that this agent found, each with the right one, checked against the files as they are."""
    path = r.dir / who / "text-fixes.json"
    if not path.exists():
        return []
    fixes, where, texts = load_records(path, "fixes"), path.relative_to(ROOT).as_posix(), {}
    if not fixes or not all(filled(fix, "file", "problem", "old", "new") for fix in fixes):
        raise Refused(f'{where} must look like {{"fixes": [{{"file": "docs/a.md", "problem": "what is wrong, with the evidence", '
                      '"old": "the exact text now", "new": "the corrected text"}]}. Without a wrong sentence, remove the file')
    for fix in fixes:
        name = fix["file"]
        inside = relative_to_root(name, ROOT)
        if inside != name or not DOCUMENT.search(name) or tool.OWN_FILES.search(name) or excluded(name, bookkeeping()) \
                or name == r.rules_file or not (ROOT / name).is_file():
            raise Refused(f"{where}: {name} is not a document of this repo that can be corrected this way. Record FAIL, so that a worker changes it")
        text = texts.setdefault(name, (ROOT / name).read_bytes().decode("utf-8"))
        if fix["old"] == fix["new"] or text.count(fix["old"]) != 1:
            raise Refused(f"{where}: the `old` text for {name} must be in the file exactly once, and `new` must differ: {fix['old'][:80]!r}")
        texts[name] = text.replace(fix["old"], fix["new"])
    return [{**{key: fix[key] for key in ("file", "problem", "old", "new")}, "by": who, "round": r.s["round"]} for fix in fixes]


def correct_text(r, who, fixes):
    """Put the corrected sentences in the documents and return the new state of the code.

    No program reads these files, so what was found out about the code still holds. The checks and evals run again all the same.
    """
    for fix in fixes:
        path = ROOT / fix["file"]
        path.write_bytes(path.read_bytes().decode("utf-8").replace(fix["old"], fix["new"]).encode("utf-8"))
    fp = fingerprint()
    r.s["text_fixes"], r.s["text_fixed"] = r.s.get("text_fixes", []) + fixes, fp
    if r.s["flows"]["done"]:
        r.s["flows"]["done"]["fingerprint"] = fp
    if who == "judge":
        r.s["records"]["verifier"]["fingerprint"] = fp
        grades = r.dir / "judge" / "grades.json"
        save(grades, {**load(grades), "code": fp})
    r.log("text_fixes", who=who, files=sorted({fix["file"] for fix in fixes}))
    return fp


def text_fix_lines(r):
    return [f"- {fix['file']}: {fix['problem']}" for fix in r.s.get("text_fixes", [])]


def check_failing_evals(r, fp, faulty):
    """A verifier who passes the code says what is wrong with each eval that fails on it."""
    evals = r.s["evals"]
    if not evals or evals["fingerprint"] != fp:
        raise Refused("run `factory.py run-evals` on the current code first")
    unexplained = [e["id"] for e in evals["results"] if not e["pass"] and e["id"] not in faulty]
    if unexplained:
        raise Refused(f"PASS refused, these evals fail: {', '.join(unexplained)}. Find out why. If the product is wrong, record FAIL. If the "
                      f"eval itself is wrong, prove it in the report and add `--faulty-evals {','.join(unexplained)}`")


def name_faulty_evals(r, a, fp):
    """Evals that are wrong themselves are corrected without a repair round, but only if nothing else is in the way."""
    unknown = [name for name in a.faulty_evals if name not in r.s["eval_ids"]]
    if unknown:
        raise Refused(f"unknown evals: {', '.join(unknown)}")
    defects = report_section(r.dir / a.who / "report.md", "Eval defect")
    unproven = [name for name in a.faulty_evals if not re.search(rf"\b{re.escape(name)}\b", defects)]
    if unproven:
        raise Refused(f"prove it for {', '.join(unproven)} in {r.rel}/{a.who}/report.md under the heading `## Eval defect`: what the eval gets "
                      "wrong, the evidence that the product is right, and the smallest correction")
    if a.who == "judge":
        judge_gate(r, fp, faulty=a.faulty_evals)
    r.s["faulty_evals"] = {"ids": a.faulty_evals, "by": a.who}


def require_current_report(r, who, label, expected):
    """A report counts only for what it names, so one from an earlier state can't be reused."""
    path = r.dir / who / "report.md"
    if not path.exists():
        raise Refused(f"write your report to {r.rel}/{who}/report.md first")
    if not re.search(rf"^{label}:\s*`?{expected}`?\s*$", path.read_text(encoding="utf-8"), re.M):
        raise Refused(f"{r.rel}/{who}/report.md is not about the current state. Check it again, then put "
                      f"`{label}: {expected}` on a line of its own in the report.")


def judge_gate(r, fp, faulty=()):
    r.check_frozen()
    v = r.record("verifier")
    if not v or v["verdict"] != "PASS":
        raise Refused("the verifier has not passed the current code")
    r.check_flows()
    r.check_logs()
    ev = r.s["evals"]
    if not ev or ev["fingerprint"] != fp:
        raise Refused("run `factory.py run-evals` on the current code first")
    if ev["tree_changed"]:
        raise Refused("PASS refused, an eval changed source files")
    ran = {e["id"]: e["pass"] for e in ev["results"]}
    grades = r.dir / "judge" / "grades.json"
    rub = {x.get("id"): x for x in load_records(grades, "rubric")}
    req = {x.get("id"): x for x in load_records(grades, "requirements")}
    if (load(grades, {}) or {}).get("code") != fp:
        raise Refused(f'grades.json is not about the current code. Grade it again and set "code": "{fp}"')
    bad = []
    fresh = [e["id"] for e in new_evals(r)]
    for e in r.evals():
        if e["id"] in faulty:
            continue
        if e.get("type", "command") == "command":
            if not ran.get(e["id"]):
                bad.append(f"eval {e['id']} {'failed' if e['id'] in ran else 'was not run'}")
        elif e["id"] in fresh and not (rub.get(e["id"], {}).get("pass") is True and rub[e["id"]].get("evidence")):
            bad.append(f"rubric {e['id']} not passed with evidence in grades.json")
    for ac in r.criteria_now():
        if not (req.get(ac, {}).get("met") is True and req[ac].get("evidence")):
            bad.append(f"{ac} not marked met with evidence in grades.json")
    if bad:
        raise Refused("PASS refused:\n  - " + "\n  - ".join(bad))


def went_wrong(r):
    """What the memory agent could learn from, as the engine saw it. Empty after a clean run."""
    reasons = []
    if r.s["round"]:
        reasons.append("repair rounds")
    if r.events_in_slice("amend_evals"):
        reasons.append("corrected evals")
    if len(r.events_in_slice("design_ok")) > 1:
        reasons.append("a revised design")
    if r.events_in_slice("stray_files"):
        reasons.append("changed files that no task owned")
    if any(event["failed"] and not event.get("baseline") for event in r.events_in_slice("checks", "evals", "flows")):
        reasons.append("failed checks or evals")
    if any(event["verdict"] == "FAIL" for event in r.events_in_slice("verdict")):
        reasons.append("a failed verdict")
    if r.events_in_slice("lesson"):
        reasons.append("a lesson an agent reported")
    return reasons


def memory_recorded(r):
    return (r.s["records"].get("memory") or {}).get("round") == r.s["round"]


def memory_step(r):
    """The learned rules need their section in the rules file, which a project without its own copy gets only now."""
    text = read_rules()
    if not split_rules(text) and RULES_START not in text and RULES_END not in text:
        text = add_rules(text or f"# {r.rules_file}\n")
        (ROOT / r.rules_file).write_text(text, encoding="utf-8")
        (r.dir / "rules-before.md").write_text(text, encoding="utf-8")
        tool.load_rules_from(ROOT, r.rules_file)
    return f"launch {AGENT}memory"


def memory_due(r):
    """The memory agent runs once per round, and only when there is something to learn from."""
    return bool(went_wrong(r)) and not memory_recorded(r)


def check_memory(r):
    text = read_rules()
    cur, old = split_rules(text), split_rules((r.dir / "rules-before.md").read_text(encoding="utf-8"))
    if not cur and (old or RULES_START in text or RULES_END in text):
        raise Refused(f"{r.rules_file} must hold {RULES_START} and {RULES_END} exactly once, in that order")
    if old and (old[0], old[2]) != (cur[0], cur[2]):
        raise Refused("only the text between the factory rules markers may change; restore the rest")
    rules = rule_lines(read_rules())
    if len(rules) > 40:
        raise Refused(f"{len(rules)} learned rules; merge or drop until there are 40 or fewer")
    if not (r.dir / "memory" / "report.md").exists():
        raise Refused(f"write {r.rel}/memory/report.md first (root causes, and which rules you added or why none)")


def cmd_rework(a):
    r = Run()
    r.check_builds()
    if r.s.get("faulty_evals") and not a.reason:
        raise Refused("only evals are at fault, so no repair round is needed. Run `factory.py next`")
    failed = [w for w in ("verifier", "judge") if (r.record(w) or {}).get("verdict") == "FAIL"]
    if (r.log_record() or {}).get("verdict") == "FAIL":
        failed.append("log-checker")
    if not failed and not a.reason:
        raise Refused("nothing has failed on the current code; pass --reason if a worker is blocked")
    if r.s["round"] >= r.s["max_rounds"]:
        raise Refused(f"all {r.s['max_rounds']} repair rounds are used. Run {AGENT}memory, then `abort --reason ...`.")
    r.s["round"] += 1
    r.s["plan_ok"], r.s["phase"] = False, "repair"
    for t in r.in_progress():
        r.s["tasks"][t["id"]] = "todo"
    r.s["last_failure"] = a.reason or "FAIL from " + " and ".join(failed)
    r.s.pop("faulty_evals", None)
    r.save()
    r.log("rework", round=r.s["round"], reason=r.s["last_failure"])
    print(next_step(r))


def cmd_wait(a):
    r = Run()
    r.s["waiting"] = a.question
    r.save()
    r.log("needs_input", question=a.question)
    print("paused. Ask the user now; run `resume` once they answer.")


LEAVE_SESSION = "archive the earlier session: it only watches, and every message there reads its whole conversation again."


def cmd_resume(a):
    r = Run()
    if a.session:
        transcript = check_guarded(a.session).get("transcript")
        if transcript not in r.s.setdefault("transcripts", []):
            r.s["transcripts"].append(transcript)
    r.s["waiting"] = None
    if a.session:
        before = r.s["session"]
        if before and before != a.session:
            r.s["moved_from"] = [*r.s.get("moved_from", []), before]
            print(f"The run moved here. Tell the user to {LEAVE_SESSION}")
            if r.design_approved() and tool.WORDS["restart"]:
                print(f"The hourly job of the earlier session doesn't work here, so {tool.WORDS['restart']}")
        r.s["moved_from"] = [session for session in r.s.get("moved_from", []) if session != a.session]
        r.s["session"] = a.session
        write_atomic(r.dir / "session", a.session)
    r.save()
    print(next_step(r))


def review_summary(r):
    last = r.s["design"]["review"]
    if not last:
        return "not reviewed by the principal engineer"
    if r.changes_made():
        return f"passed by the principal engineer with changes: {', '.join(fix['id'] for fix in r.fixes()) or 'all dropped'}"
    return f"principal engineer review: {last['verdict']}" + ("" if r.design_review() else " on an earlier version")


def report(r, headline, passed=False):
    files = changed_files()
    ev = {e["id"]: e for e in r.s.get("past_results", []) + (r.s["evals"] or {}).get("results", [])}
    before = {e["id"]: e["pass"] for e in r.s.get("evals_before", [])}
    g = {x.get("id"): x for folder in [*finished_slices(r), r.dir] for x in load_records(folder / "judge" / "grades.json", "rubric")}
    mark = lambda ok: "pass" if ok else "FAIL" if ok is False else "not run"
    L = [f"# {r.s['title']}", "", headline, "", f"- Run: `{r.id}`", f"- Repair rounds used: {r.s['round']}",
         f"- Mode: {r.mode}", f"- Code fingerprint: `{fingerprint()}`",
         "- " + (f"Started on branch: `{r.s['baseline']['branch']}`" + ("" if r.mode in ("commit", "push") else ", nothing committed or pushed")
                  if has_git() else f"This folder has no git. See the change with `{ENGINE} diff`"), "",
         "## Files changed", ""] + [f"- `{f}`" + (" (already changed before the run)" if f in r.s["dirty_at_start"] else "") for f in files]
    if r.s["design"]["approved"]:
        L += ["", "## Design", "", f"{load_design(r).get('recommended')}, approved by you; {review_summary(r)}. Details: {r.rel}/design.json"]
    if r.s.get("slices"):
        L += ["", "## Slices", ""] + slice_report(r, passed)
    L += ai_report(r) if r.s["design"]["approved"] else []
    L += ["", "## Checks", ""] + [f"- {c['name']}: {mark(c['pass'])}" for c in (r.s["checks"] or {}).get("results", [])]
    was = [c["name"] for c in (r.s["baseline_checks"] or {}).get("results", []) if not c["pass"]]
    if was:
        L += ["", "Already failing before the run: " + ", ".join(was)]
    L += flow_report(r)
    L += model_report(r) + usage_report(r)
    if r.mode == "read-only":
        return L + ["", "## Findings", "", f"In {r.rel}/verifier/report.md"]
    L += ["", "## Evals", "", "| Eval | Category | Before | After |", "|---|---|---|---|"]
    for e in r.evals():
        if e.get("type", "command") == "command":
            L.append(f"| {e['id']} | {e['category']} | {mark(before.get(e['id']))} | {'not run' if ev.get(e['id'], {}).get('skipped') else mark(ev.get(e['id'], {}).get('pass'))} |")
        else:
            L.append(f"| {e['id']} (rubric) | {e['category']} | - | {mark(g.get(e['id'], {}).get('pass'))} |")
    if r.s["amendments"]:
        L += ["", "## Evals corrected during the run", ""] + [f"- Round {x['round']}: {x['reason']}" for x in r.s["amendments"]]
    if r.s.get("text_fixes"):
        L += ["", "## Sentences corrected in documents", "", "The agent named wrote the new text, and the engine put it in. Look at these yourself.", ""]
        L += [f"- `{fix['file']}` ({fix['by']}): {fix['problem']} Now: {fix['new']}" for fix in r.s["text_fixes"]]
    before = rule_lines((r.dir / "rules-before.md").read_text(encoding="utf-8"))
    new = [rule for rule in rule_lines(read_rules()) if rule not in before]
    return L + ["", f"## Rules added to {r.rules_file}", ""] + (new or ["None. Nothing went wrong, so there was nothing to learn from." if passed and not memory_recorded(r) else "None"])


def close(r, phase, lines):
    write_atomic(r.dir / "report.md", "\n".join(lines) + "\n")
    r.s["phase"], r.s["finished"], r.s["final_fingerprint"] = phase, now(), fingerprint()
    r.save()
    r.log(phase)
    write_atomic(ACTIVE, "")
    print("\n".join(lines))
    print(f"\nFull report: {r.rel}/report.md")


def git_write(*args):
    """Git with the user's own hooks and signing, and no way to wait for input that never comes."""
    try:
        done = subprocess.run(["git", "--literal-pathspecs", *args], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, errors="replace", timeout=480, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except subprocess.TimeoutExpired:
        raise Refused(f"git {args[0]} took longer than 8 minutes")
    if done.returncode:
        raise Refused(f"git {args[0]}: {(done.stderr or done.stdout).strip()[-1500:]}")


def new_branch_name(title):
    base = "factory/" + (re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50].strip("-") or "change")
    taken = set(git("for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes").decode().split())
    names = [base] + [f"{base}-{number}" for number in range(2, 100)]
    return next(name for name in names if not any(ref.endswith("/" + name) for ref in taken))


def commit_to_branch(r, files, branch):
    """Commit exactly `files` to a new branch, or leave everything as it was and say why not."""
    base = r.s["baseline"]
    git_write("switch", "-q", "-c", branch)
    try:
        git_write("add", "-A", "--", *files)
        git_write("commit", "-q", "-m", f"{r.s['title']}\n\nBuilt and verified by software factory run {r.id}.", "--only", "--", *files)
    except Refused:
        git_write("reset", "-q", "--", *files)
        git_write("switch", "-q", *(["--detach", base["head"]] if base["branch"] == "HEAD" else [base["branch"]]))
        git_write("branch", "-q", "-D", branch)
        raise


def ship(r, files):
    """Commit, and in push mode push, what was just verified. Returns lines for the report.

    A failure here doesn't undo the verdict: the work is good and still in the working tree or on the branch.
    """
    if not files:
        return ["The code did not change, so there is nothing to commit."]
    verified, branch = {f: file_state(f) for f in files}, new_branch_name(r.s["title"])
    r.s["shipping"] = branch
    r.save()
    try:
        commit_to_branch(r, files, branch)
    except Refused as e:
        return ["**Not committed.** The verified changes are still in the working tree.", "", "```", str(e), "```"]
    finally:
        r.s["shipping"] = None
    lines = [f"Committed to `{branch}`, which is checked out now."]
    committed = set(git("diff", "--name-only", "-z", "--no-renames", "HEAD~1", "HEAD").decode().strip("\0").split("\0"))
    altered = sorted(set(files) ^ committed | {f for f in files if file_state(f) != verified[f]} | set(changed_files()) & set(files))
    if altered:
        return lines + ["", "**Not pushed.** A commit hook changed the code after it was verified: " + ", ".join(altered) +
                        ". Review that before you push."]
    if git("status", "--porcelain", "--", r.rules_file):
        lines += [f"`{r.rules_file}` has uncommitted changes, such as learned rules. They are left for you."]
    if r.mode == "commit":
        return lines + [f"Not pushed. To push: `git push -u <remote> {branch}`"]
    remote = r.s["remote"]
    try:
        git_write("push", "-q", "-u", remote, f"refs/heads/{branch}:refs/heads/{branch}")
    except Refused as e:
        return lines + ["", f"**Not pushed.** To try again: `git push -u {remote} {branch}`", "", "```", str(e), "```"]
    base = r.s["baseline"]["branch"]
    return lines + [f"Pushed to `{remote}`. To open a pull request on GitHub: `gh pr create --head {branch}"
                    + ("" if base == "HEAD" else f" --base {base}") + "`"]


def finished_slices(r):
    return [r.dir / "slices" / name for name in r.s.get("slices_done", [])]


def slice_report(r, passed):
    current, lines = r.slice(), []
    passed = passed and (r.record("judge") or {}).get("verdict") == "PASS"
    for part in r.s["slices"]:
        state = ("verified and graded" if part["id"] in r.s.get("slices_done", []) or (passed and part == current)
                 else "**not finished**" if part == current and r.s["plan_ok"] else "**not built**")
        lines.append(f"- {part['id']}, {part['title']}: {state} ({', '.join(part['covers'])})")
    if (r.slices_left() or not passed) and untested_fixes(r):
        lines += ["", "Changes the principal engineer asked for that no test covers yet: " + ", ".join(fix["id"] for fix in untested_fixes(r))]
    return lines


def print_slice(r):
    """Tell the verifier and the judge which part of a large request they are looking at."""
    part = r.slice()
    if not part:
        return
    names = [each["id"] for each in r.s["slices"]]
    print(f"Slice {part['id']} ({names.index(part['id']) + 1} of {len(names)}), {part['title']}: {', '.join(part['covers'])}. "
          f"`{ENGINE} diff --slice` shows what it changed.")
    if r.s.get("slices_done"):
        print(f"Verified before, and must still work: {', '.join(r.s['slices_done'])}")
    if r.slices_left():
        print("Not built yet, so not a fault: " + "; ".join(f"{each['id']} ({', '.join(each['covers'])})" for each in r.slices_left()))
        if r.s["flows"]["names"]:
            print("The personalised tests run with the last slice.")


SLICE_REPORTS = ("verifier", "judge", "memory")


def keep_slice(r, folder):
    """Copy the reports of a finished slice and the code it ended with to its own folder."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in SLICE_REPORTS:
        shutil.copytree(r.dir / name, folder / name, dirs_exist_ok=True)
    states = {rel: file_state(rel) for rel in changed_files()}
    for rel, state in states.items():
        if state[0] in "FX":
            (folder / "code" / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, folder / "code" / rel)
    save(folder / "code.json", states)


def print_slice_diff(r, only_names):
    """The change since the last finished slice, so that nobody has to read the earlier ones again."""
    if not r.slice():
        raise Refused("this run has no slices; use `diff`")
    folder = (finished_slices(r) or [None])[-1]
    states = load(folder / "code.json") if folder else {}
    for rel in sorted({*states, *changed_files()}):
        if rel in states and states[rel] == file_state(rel):
            continue
        saved = folder / "code" / rel if folder else None
        old = (saved.read_bytes() if saved.is_file() else b"") if rel in states else git("show", f"HEAD:{rel}", ok=(0, 128))
        path = ROOT / rel
        new = os.readlink(path).encode() if path.is_symlink() else path.read_bytes() if path.is_file() else b""
        if only_names:
            print(rel)
        elif b"\0" in old + new:
            print(f"--- a/{rel}\n+++ b/{rel}\nBinary file changed")
        else:
            before, after = (text.decode(errors="replace").splitlines() for text in (old, new))
            print("\n".join(difflib.unified_diff(before, after, f"a/{rel}", f"b/{rel}", lineterm="")) or f"{rel}: only its mode or type changed")


def cmd_next_slice(a):
    r = Run()
    r.check_builds()
    r.check_untouched()
    r.check_frozen()
    if not r.slices_left():
        raise Refused("there is no slice after this one. Run `factory.py next`.")
    check_passed(r)
    part = r.slice()
    past, results = eval_digests(r, [e["id"] for e in r.evals()]), r.s["evals"]["results"]
    keep_slice(r, r.dir / "slices" / part["id"])
    r.s.setdefault("slices_done", []).append(part["id"])
    r.s.update(past_evals=past, past_results=results, plan_ok=False, evals_hash=None, evals=None, checks=None, records={}, round=0, phase="plan",
               slice_code=fingerprint())
    r.save()
    for name in SLICE_REPORTS:  # only now, so that an interrupted call can be repeated
        shutil.rmtree(r.dir / name)
        (r.dir / name).mkdir()
    r.log("slice_done", slice=part["id"])
    cost, total = cost_so_far(r)
    if total:
        cost += f" This slice: {rounded(total - r.s.get('cost_before_slice', 0))}."
        r.s["cost_before_slice"] = total
        r.save()
    print(f"slice {part['id']} is finished: {part['goal']} Tell the user in one line, with what it cost, and that they can stop here or let it go on.")
    print("\n".join(filter(None, (cost, move_note(r)))))
    print(next_step(r))


def cmd_finish(a):
    r = Run()
    r.check_untouched()
    r.check_frozen()
    if r.mode == "read-only":
        r.check_unchanged()
        if not r.record("verifier"):
            raise Refused(f"{AGENT}verifier has not recorded its report yet")
        r.check_logs()
        close(r, "done", report(r, "**Read-only run finished. Nothing in the repo changed.**"))
        return
    untouched = bool(r.s.get("slices_done")) and fingerprint() == r.s["slice_code"]  # nothing was built since the last slice
    left = r.slices_open() if a.stop_here and untouched else r.slices_left()
    if left and not a.stop_here:
        raise Refused(f"slices are left: {', '.join(part['id'] for part in left)}. Run `next-slice`. Only if the user wants to stop "
                      "with what works now, run `finish --stop-here`")
    if left != r.slices_open() or not left:
        check_passed(r)
    untested = "; ".join(each["decides"].rstrip(".") for each in ai_untested(r))
    headline = "**Verified and judged. Ready for your review.**"
    if left:
        built = [part["id"] for part in r.s["slices"] if part not in left]
        headline = f"**Verified and judged up to slice {built[-1]}. Not built, because you stopped here: {', '.join(part['id'] for part in left)}.**"
    if untested:
        headline += f"\n\n**No real AI model was tried for: {untested}. The tests only show what happens after each answer. Try it with a real model before you rely on it.**"
    lines = report(r, headline, passed=True)
    if r.mode in ("commit", "push"):
        lines += ["", "## Commit and push", ""] + ship(r, changed_files())
    close(r, "done", lines)


def check_passed(r):
    """Everything that must hold before a slice, or the whole request, counts as finished."""
    r.check_design_approved()
    left = [t["id"] for t in r.tasks() if r.status(t["id"]) != "done"]
    if left or not r.s["plan_ok"]:
        raise Refused("tasks not finished: " + ", ".join(left))
    for who in ("verifier", "judge"):
        if (r.record(who) or {}).get("verdict") != "PASS":
            raise Refused(f"{who} has not passed the code as it is now")
    if (r.s["checks"] or {}).get("fingerprint") != fingerprint():
        raise Refused("run `factory.py checks` on the current code first")
    if broken_checks(r):
        raise Refused("checks fail: " + ", ".join(broken_checks(r)))
    judge_gate(r, fingerprint())
    if memory_due(r):
        raise Refused(f"{AGENT}memory has not run for this round, and there was {', '.join(went_wrong(r))}")
    if memory_recorded(r):
        check_memory(r)


def cmd_abort(a):
    if a.force:
        run_id = active_id()
        if not run_id:
            raise Refused("no active factory run")
        write_atomic(ACTIVE, "")
        print(f"run {run_id} closed without a report: {a.reason}. The code and .factory/runs/{run_id}/ are untouched.")
        return
    try:
        r = Run()
        close(r, "stopped", report(r, f"**Stopped, not finished:** {a.reason}"))
    except Refused as e:
        raise Refused(f"{e}\nIf the run's own files are damaged, close it with `abort --force --reason ...`.")


def ask_user(question, options, purpose, typed):
    """How to get a decision that a hook records: by clicking where the coding tool has that, and by typing."""
    by_typing = f"run `needs-input \"{purpose} by typing {tool.WORDS['command']} {typed}\"` and ask for that"
    if not tool.ASK_WITH:
        return by_typing
    return (f"ask with {tool.ASK_WITH}, using exactly the question \"{question}\" and the options {options}. "
            f"If you can't ask that way, {by_typing}")


def log_step(r):
    if r.logs_due() == "check":
        return f"launch {AGENT}log-checker, because the user asked for the logs"
    return (f"the logs are unavailable, see {r.rel}/log-check/report.md. Tell the user why, then "
            + ask_user(logs_question(r), "`Go on without logs`, `Try again` and `Stop`", "go on without the logs", "skip-logs"))


def design_step(r):
    """What is still needed before the user has approved the design, or None."""
    folder = r.rel
    if r.design_approved():
        return None
    if not r.design_checked():
        what = "revise" if (r.dir / "design.json").exists() else "write"
        return f"launch {AGENT}orchestrator to {what} {folder}/design.json from {folder}/requirements.md and run `design-ok`" + size_note(r)
    if r.design_review_due():
        return f"launch {AGENT}principal-engineer to review " + ("what changed in the design since its last review" if r.past_reviews() else "the design")
    verdict = (r.design_review() or {}).get("verdict")
    if verdict == "CHANGES":
        return f"launch {AGENT}orchestrator to put the changes in {folder}/fixes.json into design.json and run `design-ok`"
    if verdict == "FAIL" and r.design_reviews_done() < MAX_DESIGN_REVIEWS:
        return (f"launch {AGENT}orchestrator to answer {folder}/design-review/report.md in design.json and run `design-ok`")
    return f"run `{ENGINE} design`, show the user that page, then " + ask_user(
        approval_question(r), "`Approve`, `Change it`, `Principal engineer review` and `Stop`", "approve the design", "approve")


LONG_COMMAND = "It can take long: if your shell has a time limit, run it in the background and wait for it"


def next_step(r):
    """The one thing the conductor should do now. Safe to call at any time."""
    s, d = r.s, r.rel
    part = r.slice()
    where = f"slice {part['id']}, {s['slices'].index(part) + 1} of {len(s['slices'])} | " if part else ""
    head = f"[factory {r.id} | {where}round {s['round']}/{s['max_rounds']}] NEXT: "
    if s["waiting"]:
        return head + f"waiting for the user: {s['waiting']}. After the answer, run `resume`."
    if not criteria(r):
        return head + f"collect the requirements and write {d}/requirements.md with criteria as `- AC1: ...`"
    if not s["baseline_checks"]:
        return head + f"run `{ENGINE} checks --baseline`"
    flows_due = f"; it also runs the personalised tests the user asked for: {', '.join(s['flows']['names'])}" if s["flows"]["names"] and not r.slices_left() else ""
    if r.mode == "read-only":
        if not r.record("verifier"):
            return head + f"launch {AGENT}verifier for a read-only run" + flows_due
        if r.logs_due():
            return head + log_step(r)
        return head + f"run `{ENGINE} finish` and give the user the findings"
    if design_step(r):
        return head + design_step(r)
    if not s["plan_ok"]:
        if s["round"]:
            return head + (f"launch {AGENT}orchestrator to add repair tasks to {d}/plan.json. Reason: "
                           f"{s.get('last_failure')}. Findings: {d}/verifier/report.md, {d}/judge/report.md")
        if s.get("slices_done"):
            return head + f"launch {AGENT}orchestrator to add slice {part['id']} ({part['title']}) to {d}/plan.json and {d}/evals.json"
        restart = f"first, unless this session has done it already, {tool.WORDS['restart']} Then " if tool.WORDS["restart"] else ""
        return head + restart + (f"launch {AGENT}orchestrator to write {d}/plan.json and {d}/evals.json for "
                       + (f"slice {part['id']} ({part['title']}) of " if part else "") + "the approved design")
    if r.in_progress():
        tasks = "\n".join(f"  {t['id']}: {t['title']}  (owns {', '.join(t['files'])})" for t in r.in_progress())
        return head + (f"launch one {AGENT}worker for each of these tasks that has none yet, all in one message. When one reports DONE, "
                       f"run `task-done <id>`; if one is blocked, wait for the others, then `rework --reason ...`\n{tasks}")
    if any(r.status(t["id"]) != "done" for t in r.tasks()):
        return head + f"run `{ENGINE} wave` and launch the workers it lists"
    spent = s["round"] >= s["max_rounds"]
    faulty = s.get("faulty_evals")
    if faulty and len(s["amendments"]) >= MAX_EVAL_CORRECTIONS:
        return head + (f"the evals were corrected {len(s['amendments'])} times and {', '.join(faulty['ids'])} is still faulty. Show the user "
                       f"{d}/{faulty['by']}/report.md and ask whether {AGENT}orchestrator should correct it once more or the run should end")
    if faulty:
        return head + (f"launch {AGENT}orchestrator to correct only the faulty evals {', '.join(faulty['ids'])} and run `amend-evals`. The proof is "
                       f"in {d}/{faulty['by']}/report.md. This uses no repair round")
    fp = fingerprint()
    failed = "FAIL" in [(r.record(who) or {}).get("verdict") for who in ("verifier", "judge")]
    if not failed and (s["checks"] or {}).get("fingerprint") != fp:
        return head + f"run `{ENGINE} checks`. {LONG_COMMAND}"
    if not failed and broken_checks(r):
        failing = ", ".join(broken_checks(r))
        if not spent:
            return head + f"run `{ENGINE} rework --reason \"these checks fail: {failing}. Output in {d}/logs/\"`; no verifier is needed to see that"
        if r.record("verifier"):  # it passed the code before sentences in documents were corrected
            return head + f"run `{ENGINE} abort --reason \"these checks fail: {failing}\"` and tell the user"
    if not failed and (s["evals"] or {}).get("fingerprint") != fp:
        return head + f"run `{ENGINE} run-evals`. {LONG_COMMAND}"
    silent = [e["id"] for e in (s["evals"] or {}).get("results", []) if e.get("no_model")]
    if not failed and silent:
        return head + (f"the real AI model didn't answer ({', '.join(silent)}, output in {d}/logs/). Tell the user, and ask them to start it. Then run "
                       f"`{ENGINE} run-evals` again. Only if they say to go on without it, run `{ENGINE} run-evals --without-model`; the report "
                       "then says that the AI decision is untested")
    for who in ("verifier", "logs", "judge"):
        if who == "logs":
            if r.logs_due():
                return head + log_step(r)
            rec = r.log_record()
            if not rec:
                continue
        else:
            rec = r.record(who)
        if not rec:
            return head + f"launch {AGENT}{who}" + (flows_due if who == "verifier" else "")
        if rec["verdict"] == "FAIL":
            if not spent:
                return head + f"run `{ENGINE} rework`"
            if memory_due(r):
                return head + f"repair rounds are used up: {memory_step(r)}, then abort"
            return head + f"run `{ENGINE} abort --reason \"...\"` and tell the user what still fails"
    if memory_due(r):
        return head + f"{memory_step(r)}; there was {', '.join(went_wrong(r))}"
    if r.slices_left():
        return head + f"run `{ENGINE} next-slice`. If the user said they want to stop after this slice, run `{ENGINE} finish --stop-here` instead"
    return head + f"run `{ENGINE} finish` and give the user its summary"


def cmd_next(a):
    print(next_step(Run()))


def cmd_status(a):
    if active_id():
        r = Run()
        print(next_step(r))
        for part in r.s.get("slices") or []:
            state = "done" if part["id"] in r.s.get("slices_done", []) else "building" if part == r.slice() else "later"
            print(f"  {state:12} {part['id']}  {part['title']}")
        for t in r.tasks():
            print(f"  {r.status(t['id']):12} {t['id']}  {t['title']}")
        return
    done = sorted(p for p in RUNS.glob("*/state.json")) if RUNS.exists() else []
    if not done:
        print("no factory runs yet")
        return
    s = load(done[-1])
    same = s.get("final_fingerprint") == fingerprint()
    print(f"last run {s['id']}: {s['phase']}. The code " +
          ("is exactly what that run left." if same else "has changed since (edited, committed or reverted)."))


# ---------------------------------------------------------------- hooks

def on_damaged_run(event, problem):
    """Unreadable run state fails closed for the factory's own calls and leaves every other session alone."""
    session_file = RUNS / active_id() / "session"
    session = session_file.read_text().strip() if session_file.exists() else ""
    if event.kind != "before_tool" or not (event.is_factory_agent or (session and session == event.session)):
        return
    if not guard.closes_damaged_run(event):
        raise Refused(f"{problem}\nTell the user. To close the run: `{ENGINE} abort --force --reason \"...\"`")


def on_user_answer(event, r):
    """Record what the user picked, when the question is exactly one the engine asked for."""
    if event.answers.get(approval_question(r)) == "Approve":
        return approve_design(r)
    if event.answers.get(logs_question(r)) == "Go on without logs":
        return skip_logs(r)
    return None


def on_user_command(event, r):
    """Act on what the user typed after /factory. Adapters send this only for commands a person enters."""
    words = event.typed.lower().split()
    if len(words) > 1 and words[0] in ("approve", "skip-logs"):
        return (f"Nothing was recorded: `{words[0]}` counts only on its own. If the user wants changes, act on their words. "
                f"Otherwise ask them to type `{tool.WORDS['command']} {words[0]}`.")
    if words == ["approve"]:
        return approve_design(r, typed=True) if r else "There is no active factory run to approve."
    if words == ["skip-logs"]:
        return skip_logs(r) if r else "There is no active factory run."
    if not words or words[0] in COMMANDS or words[:2] == ["flow", "run"]:
        return None
    request = parse_request(event.typed)
    if is_guest():
        keep_out_of_git()
    save(request_file(event.session), {**request, "at": now()})
    note = f"The user chose mode `{request['mode']}`: {MODE_MEANS[request['mode']]}. `start` applies it."
    if request["flows"]:
        note += f" Personalised tests asked for: {', '.join(request['flows'])}."
    if request["logs"]:
        note += " A log check was asked for."
    if not r and full_session(event.transcript):
        note += (f" {full_session(event.transcript)} Before you do anything else, tell the user that the same command in a new session in this "
                 "folder is cheaper, and ask whether to go on here.")
    if request["ignored"]:
        note += (f" {', '.join(request['ignored'])} appears inside the request, so it was read as part of the work. "
                 "If the user may have meant it as an option, tell them options go before the request.")
    return note


def unrecorded_result(agent, r):
    """The command an agent still has to run before it may finish, or None."""
    recorded, command = {
        "factory-orchestrator": (False, "amend-evals --reason \"...\"") if r.s.get("faulty_evals") else
        (r.s["plan_ok"], "plan-ok") if r.design_approved() else (r.design_checked(), "design-ok"),
        "factory-principal-engineer": (bool(r.design_review()) and not r.s["design"]["review_requested"],
                                       "record design-review PASS|CHANGES|FAIL"),
        "factory-log-checker": (bool(r.log_record()), "record logs PASS|FAIL|UNAVAILABLE"),
        "factory-verifier": (bool(r.record("verifier")), "record verifier PASS|FAIL"),
        "factory-judge": (bool(r.record("judge")), "record judge PASS|FAIL"),
        "factory-memory": (memory_recorded(r), "record memory"),
    }.get(agent, (True, None))
    return None if recorded else command


def checkout_of(event):
    """The checkout a hook call is about.

    A coding tool may run the hooks of a worktree session from the main folder. The run is then found by
    its session, and before there is a run by the folder the session works in.
    """
    known, working_in = checkouts(), Path(os.path.realpath(event.working_folder or ROOT))
    here = next((folder for folder in (working_in, *working_in.parents) if folder in known), ROOT)
    for folder in (here, *known):
        active = folder / ".factory/runs/ACTIVE"
        run_id = active.read_text().strip() if active.exists() else ""
        session = folder / ".factory/runs" / run_id / "session"
        if run_id and session.exists() and session.read_text().strip() == event.session:
            return folder
    return here


def pass_to(folder, event_name, text):
    """Let the engine of another checkout answer, since it wrote the run state there."""
    done = subprocess.run([sys.executable, str(folder / ".factory/factory.py"), "hook", event_name], input=text, text=True,
                          capture_output=True, cwd=folder, env=dict(os.environ, FACTORY_HOOK_PASSED_ON="1"))
    if event_name == "prompt" and done.returncode:  # an older engine there doesn't know this event
        return
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    sys.exit(done.returncode)


def cmd_hook(a):
    text = sys.stdin.read()
    event = tool.read_event(a.event, text)
    folder = ROOT if os.environ.get("FACTORY_HOOK_PASSED_ON") else checkout_of(event)
    if folder != ROOT:
        pass_to(folder, a.event, text)
        return
    if event.kind == "before_tool" and guard.forges_user_choice(event):
        print(tool.refuse_call(f"[factory] hooks are called by {tool.NAME} only; they carry the user's own choices."))
        return
    if event.kind == "before_tool" and guard.starts_run(event):
        # proof for `start` and `resume`
        save(GUARDED / request_file(event.session).name, {"at": now(), "transcript": event.transcript})
    try:
        r = Run() if active_id() else None
    except Refused as e:
        on_damaged_run(event, e)
        return
    answer = answer_hook(event, r) or (allow_as_guest(event, r) if is_guest() and event.kind == "before_tool" else None)
    if answer:
        print(answer)


def allow_as_guest(event, r):
    """What the settings of an attached copy do for its project: approve routine calls and choose the models."""
    mine = r if r and r.s["session"] == event.session else None
    if mine:
        wanted = r.s["models"].get(tool.launched_agent(event))
        default = {role.name: tool.MODELS[role.header["tier"]] for role in read_roles(tool.WORDS)}.get(tool.launched_agent(event))
        if wanted and wanted != default:
            return tool.allow_call({**event.inputs, "model": wanted})
    return tool.allow_call() if guard.needs_no_question(event, mine) else None


def answer_hook(event, r):
    """What to tell the coding tool, in its own format, or None."""
    if event.kind == "user_command":
        try:
            note = on_user_command(event, r)
        except Refused as e:
            return tool.hold(f"[factory] {e}")
        return tool.add_note(event.kind, "[factory] " + note) if note else None
    if event.kind == "turn_start" and r and event.session in r.s.get("moved_from", []):
        return tool.add_note(event.kind, "[factory] The run goes on in another session. Don't follow it or report on it here. If the user "
                             f"hasn't heard it yet, tell them to {LEAVE_SESSION}")
    # Another session in the same repo is left alone.
    mine = bool(r) and (not r.s["session"] or r.s["session"] == event.session)
    if not (event.is_factory_agent or mine):
        return None
    if event.kind == "before_tool":
        problem = guard.problem_with(event, r)
        return tool.refuse_call("[factory] " + problem) if problem else None
    if event.kind == "after_question" and mine and not event.is_factory_agent:
        note = on_user_answer(event, r)
        return tool.add_note(event.kind, "[factory] " + note) if note else None
    if event.kind == "turn_start" and mine and not event.is_factory_agent and not event.typed.startswith("/"):
        # Saves the main session a call to ask for it.
        return tool.add_note(event.kind, next_step(r) + "\nIf the user just wrote something else, act on that first.")
    if event.kind == "stop" and mine and not r.s["waiting"] and not event.busy:
        return tool.hold(next_step(r) + f"\nIf only the user can unblock this, run `{ENGINE} needs-input "
                         "\"question\"` and ask.")
    if event.kind == "agent_stop" and r and event.is_factory_agent:
        # Not in state.json, because several agents can stop at once.
        r.log("agent_done", agent=event.agent, id=event.agent_id, models=event.models, usage=tool.read_usage(event.transcript))
    if event.kind == "agent_stop" and r and not event.held_before:
        command = unrecorded_result(event.agent, r)
        if command:
            return tool.hold(f"[factory] Your result isn't recorded. Finish, then run `{ENGINE} {command}`. "
                             "If you can't, say exactly why.")
    return None


# ---------------------------------------------------------------- entry

def main():
    p = argparse.ArgumentParser(prog="factory.py", description="Software factory engine")
    s = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help, *args):
        q = s.add_parser(name, help=help)
        for names, kw in args:
            q.add_argument(*names, **kw)
        q.set_defaults(fn=fn)

    reason = (["--reason"], {"required": True})
    add("init", cmd_init, "detect languages and checks", (["--force"], {"action": "store_true"}))
    add("generate", cmd_generate, f"write the agents and the command for {tool.NAME} from their sources",
        (["--keep"], {"action": "store_true", "help": "leave files alone that exist and differ"}),
        (["--plugin"], {"action": "store_true", "help": "write the plugin's files in the factory's own repo"}))
    add("rules-file", cmd_rules_file, "prepare the file for learned rules, or move them to another one",
        (["name"], {"nargs": "?", "help": " or ".join(tool.RULES_FILES)}))
    add("keep-settings", cmd_keep_settings, "save a worktree's settings for the other worktrees of the repo")
    add("models", cmd_models, "show the model of each agent, or change it",
        (["changes"], {"nargs": "*", "metavar": "NAME=MODEL", "help": "a tier or an agent; an empty model goes back to the default"}))
    add("usage", cmd_usage, "show the tokens a run used", (["run"], {"nargs": "?", "help": "a run's id; default: the latest"}))
    add("start", cmd_start, "start a run", (["title"], {}), (["--session"], {"default": ""}),
        (["--allow-dirty"], {"action": "store_true"}),
        (["--mode"], {"choices": MODES, "help": "go less far than the user's typed option allows"}),
        (["--flows"], {"default": "", "help": "personalised tests the user asked for: names with commas, or all"}),
        (["--logs"], {"action": "store_true", "help": "the user asked to check the logs of those tests"}))
    add("next", cmd_next, "print the next step")
    add("status", cmd_status, "show the run and its tasks")
    add("checks", cmd_checks, "run the repo's own checks", (["--baseline"], {"action": "store_true"}),
        (["--accept-failing"], {"action": "store_true"}))
    add("diff", cmd_diff, "show every change against the baseline", (["--names"], {"action": "store_true"}),
        (["--slice"], {"action": "store_true", "help": "only what changed since the last finished slice"}))
    add("design-ok", cmd_design_ok, "validate the design before review and approval")
    add("design", cmd_design, "print the design for the user to approve")
    add("design-changes", cmd_design_changes, "show what changed in the design since its last review")
    add("request-review", cmd_request_review, "have the principal engineer review the design")
    add("plan-ok", cmd_plan_ok, "validate the plan and freeze the evals")
    add("amend-evals", cmd_amend, "correct a wrong eval, on the record", reason)
    add("wave", cmd_wave, "claim the next tasks that can run in parallel")
    add("task-done", cmd_task_done, "mark tasks finished", (["ids"], {"nargs": "+"}))
    add("run-evals", cmd_run_evals, "run every command eval",
        (["--without-model"], {"action": "store_true", "help": "the user wants to go on although the real AI model doesn't answer"}))
    add("results", cmd_results, "print what the checks and evals said about the current code, without running them again")
    add("eval-changes", cmd_eval_changes, "show what the last correction changed in the evals")
    add("record", cmd_record, "record a verdict", (["who"], {"choices": ["design-review", "verifier", "logs", "judge", "memory"]}),
        (["verdict"], {"nargs": "?", "choices": ["PASS", "CHANGES", "FAIL", "UNAVAILABLE"]}),
        (["--because"], {"choices": list(FAIL_REASONS), "help": "design-review: why a FAIL and not CHANGES"}),
        (["--faulty-evals"], {"default": [], "type": lambda names: [name for name in names.split(",") if name],
                              "help": "verifier PASS or judge FAIL: evals that are wrong themselves, with commas"}),
        (["--lesson"], {"default": "", "help": "verifier and judge: a mistake that a rule for this repo could prevent"}))
    add("rework", cmd_rework, "open a repair round", (["--reason"], {"default": ""}))
    add("needs-input", cmd_wait, "pause for the user", (["question"], {}))
    add("resume", cmd_resume, "continue a run", (["--session"], {"default": ""}))
    add("flow", cmd_flow, "personalised tests, outside a run", (["action"], {"choices": ["list", "sync", "databases", "run"]}),
        (["names"], {"nargs": "*"}))
    add("run-flows", cmd_run_flows, "run the personalised tests the user asked for in this run")
    add("next-slice", cmd_next_slice, "close a verified slice of a large request and go on to the next one")
    add("finish", cmd_finish, "final gate and report",
        (["--stop-here"], {"action": "store_true", "help": "the user wants to stop after the slice that just passed"}))
    add("abort", cmd_abort, "stop the run, leave the code", reason,
        (["--force"], {"action": "store_true", "help": "close a run whose own files are damaged"}))
    add("hook", cmd_hook, f"called by {tool.NAME}", (["event"], {"choices": list(KINDS)}))
    a = p.parse_args()
    if a.cmd == "record" and a.who != "memory" and not a.verdict:
        p.error(f"record {a.who} needs PASS or FAIL")
    if a.cmd == "record" and a.verdict == "UNAVAILABLE" and a.who != "logs":
        p.error("only logs can be UNAVAILABLE")
    if a.cmd == "record" and a.verdict == "CHANGES" and a.who != "design-review":
        p.error("only a design-review can pass with CHANGES")
    if a.cmd == "record" and a.faulty_evals and (a.who, a.verdict) not in (("verifier", "PASS"), ("judge", "FAIL")):
        p.error("--faulty-evals goes with `verifier PASS` or `judge FAIL`")
    try:
        if is_guest() and a.cmd in ("start", "models", "rules-file", "flow", "init"):
            prepare_project()
        a.fn(a)
    except (Refused, FlowProblem, SourceProblem) as e:
        # In the pre hook, exit 2 blocks the call, so a broken run fails closed.
        print(f"factory: {e}", file=sys.stderr)
        sys.exit(1 if a.cmd != "hook" else 2 if a.event == "pre" else 0)
    except Exception as e:
        if a.cmd != "hook":
            raise
        print(f"factory hook failed: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(2 if a.event == "pre" and active_id() else 0)


if __name__ == "__main__":
    main()
