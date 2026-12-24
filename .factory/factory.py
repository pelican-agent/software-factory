#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Software factory engine: run state, quality gates and Claude Code hooks.

The agents do the thinking. This file does the parts that must not depend on an
agent's word: who may write where, whether checks and evals really passed, and
whether the code still matches what was verified. Standard library only,
Python 3.9+. Run `python3 .factory/factory.py --help` for the commands.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

import flows
from flows import FlowProblem, stop_group

ROOT = Path(__file__).resolve().parents[1]
FDIR = ROOT / ".factory"
RUNS = FDIR / "runs"
ACTIVE = RUNS / "ACTIVE"
REQUESTS = RUNS / "requests"  # what the user typed after /factory, per session; written by a hook only
GUARDED = RUNS / "guarded"  # sessions whose hooks saw them start or resume a run; written by a hook only
PROFILE = FDIR / "profile.json"
CLAUDE_MD = ROOT / "CLAUDE.md"
RULES_START = "<!-- factory:rules:start -->"
RULES_END = "<!-- factory:rules:end -->"
FLOWS = FDIR / "flows"
LOCAL = FDIR / "local.json"  # hosts and users on this machine; ignored by git
FLOWS_START = "<!-- factory:flows:start -->"
FLOWS_END = "<!-- factory:flows:end -->"
# How far a run may go, from least to most.
MODES = ("read-only", "local", "commit", "push")
MODE_MEANS = {"read-only": "nothing in the repo may change", "local": "changes stay uncommitted",
              "commit": "verified code is committed to a new branch",
              "push": "verified code is committed to a new branch and pushed"}
TICKET = re.compile(r"[A-Za-z][A-Za-z0-9_]*-\d+|https?://\S+")
COMMANDS = ("setup", "approve", "skip-logs", "status", "resume", "abort")  # words after /factory that don't describe work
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
# Factory bookkeeping, never part of the code being verified.
EXCLUDE = (".factory", ".claude", "CLAUDE.md")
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
    (SNAPSHOT / "info" / "exclude").write_text("\n".join(["/" + e for e in EXCLUDE] + SNAPSHOT_IGNORE) + "\n")
    git("add", "-A", ".")
    git("-c", "user.name=factory", "-c", "user.email=factory@localhost", "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=/dev/null", "commit", "-q", "--allow-empty", "-m", "baseline")


def excluded(rel):
    return any(rel == e or rel.startswith(e + "/") for e in EXCLUDE)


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
    skip = (load(PROFILE) or {}).get("ignore", [])
    return sorted(f for f in out if f and not excluded(f) and not owns(skip, f))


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

    def design_review_due(self):
        design = load_design(self)
        return bool(design.get("review_triggers") or self.s["design"]["review_requested"]) and not self.design_review()

    def design_checked(self):
        return self.s["design"]["checked"] == self.design_hash()

    def design_approved(self):
        return self.s["design"]["approved"] == self.design_hash()

    def check_design_approved(self):
        if not self.design_approved():
            raise Refused("the user has not approved the design as it is now. Run `factory.py next`.")

    def unowned_changes(self):
        """Files changed in this run that no task owns, however the change was made."""
        allowed = [g for t in self.tasks() for g in t.get("files", [])]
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
        """In a read-only run a failing flow is a finding to report, so it only has to have run."""
        if not self.s["flows"]["names"]:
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
        if not self.s["logs"] or self.s["logs"]["skipped"]:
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
                          "factory-orchestrator must run `amend-evals --reason ...`.")


def profile():
    p = load(PROFILE)
    if not p or not p.get("checks"):
        raise Refused(".factory/profile.json has no checks. Run `factory.py init`, then fill in the "
                      "commands that build, lint and test this repo.")
    return p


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


# ---------------------------------------------------------------- globs

def glob_re(g):
    out, i = "", 0
    while i < len(g):
        if g.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif g.startswith("**", i):
            out, i = out + ".*", i + 2
        elif g[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif g[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(g[i]), i + 1
    return re.compile(out + r"\Z")


def owns(globs, rel):
    return any(glob_re(g).match(rel) for g in globs)


def overlap(a, b):
    wild = re.compile(r"[*?]")
    for x in a:
        for y in b:
            if not wild.search(y) and glob_re(x).match(y):
                return True
            if not wild.search(x) and glob_re(y).match(x):
                return True
            if wild.search(x) and wild.search(y):
                px, py = wild.split(x)[0], wild.split(y)[0]
                if px.startswith(py) or py.startswith(px):
                    return True
    return False


# ---------------------------------------------------------------- commands

MANIFESTS = ("package.json", "pom.xml", "build.gradle", "build.gradle.kts", "go.mod", "Cargo.toml", "pyproject.toml",
             "setup.py", "requirements.txt", "Gemfile", "composer.json", "mix.exs", "pubspec.yaml", "Package.swift",
             "*.sln", "*.csproj")
SKIP_DIRS = {"node_modules", "vendor", "target", "build", "dist", "venv", "Pods", "out"}


def is_project(d):
    return any(next(d.glob(m), None) for m in MANIFESTS)


def children(d):
    return sorted(x for x in d.iterdir() if x.is_dir() and not x.name.startswith(".") and x.name not in SKIP_DIRS)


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
    save(PROFILE, {"languages": sorted(set(langs)), "checks": checks, "conventions": docs, "ignore": [],
                   "max_parallel_workers": 3, "max_repair_rounds": 3, "notes": []})
    print(f"detected {', '.join(sorted(set(langs))) or 'no language'}; "
          f"checks: {', '.join(c['run'] for c in checks) or 'NONE, `/factory setup` will help you add them'}")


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
            option, _, value = words.pop(0)[2:].partition("=")
            if option in MODES:
                modes.add(option)
            elif option == "logs":
                logs = True
            elif option == "flows":
                value = value or (words.pop(0) if words and not words[0].startswith("--") else "")
                if not value:
                    raise Refused("--flows needs names, such as `--flows create-order,refund`, or `--flows all`.")
                flow_names.extend(name for name in value.split(",") if name)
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
        raise Refused("the factory's hooks did not see this command, so nothing would guard the run. Usually the folder is "
                      "not trusted, the factory was attached after this session began, or `--session` is missing or wrong. "
                      "Tell the user to trust the folder and open a new session in it.")
    seen.unlink()


def choose_mode(asked, request):
    """The user's typed option sets the limit. An agent may go lower than that, never higher."""
    allowed = request.get("mode", "local")
    if asked and MODES.index(asked) > MODES.index(allowed):
        raise Refused(f"only the user can choose `{asked}`, by typing `/factory --{asked} <request>`. "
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
        raise Refused(f"no flow called {', '.join(unknown) or 'anything'}. Available: {', '.join(known) or 'none; `/factory setup` adds them'}")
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
                      + (f"None of {', '.join(names)} has it; `/factory setup` can add it." if names else ""))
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
    """Called by hooks only, on the user's own choice. Returns what to tell Claude."""
    if r.logs_due() != "ask":
        return "There is no unavailable log check to skip."
    r.s["logs"]["skipped"], r.s["waiting"] = True, None
    r.save()
    r.log("logs_skipped")
    return "The user chose to go on without the logs. The report will say they were not verified. Run `factory.py next`."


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
    """The part of CLAUDE.md that remembers the flows. It names databases by label only, since the file is shared."""
    lines = []
    for name, flow in flows.load_flows(FLOWS).items():
        databases = sorted({step["db"] for step in flow["steps"] if "db" in step})
        facts = ([f"database: {', '.join(databases)}"] if databases else []) + ["writes data" if flow["writes"] else "reads only"]
        lines += [f"- `{name}`: {flow['description']} ({'; '.join(facts)})", f"  Run: `python3 .factory/factory.py flow run {name}`"]
    if not lines:
        return ""
    return "\n".join([FLOWS_START, "### Personalised tests", "",
                      "Run these only when the user asks. Never run them on your own. Defined in `.factory/flows/`; "
                      "`/factory setup` adds or changes them.", "", *lines, FLOWS_END])


def sync_flow_section():
    """Make CLAUDE.md match the flow files. Returns whether it changed."""
    old = CLAUDE_MD.read_text(encoding="utf-8") if CLAUDE_MD.exists() else ""
    if (old.count(FLOWS_START), old.count(FLOWS_END)) not in ((0, 0), (1, 1)) or old.find(FLOWS_START) > old.find(FLOWS_END):
        raise Refused(f"CLAUDE.md must hold {FLOWS_START} and {FLOWS_END} once each, in that order, or not at all")
    section = flow_section()
    if FLOWS_START in old:
        before, _, rest = old.partition(FLOWS_START)
        after = rest.partition(FLOWS_END)[2]
        new = before + section + after if section else before.rstrip() + "\n" + after.lstrip("\n")
    else:
        new = old.rstrip() + "\n\n" + section + "\n" if section else old
    if new != old:
        CLAUDE_MD.write_text(new, encoding="utf-8")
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
        print(f"{len(known)} flows are valid; CLAUDE.md " + ("updated" if changed else "already up to date"))
    elif a.action == "list":
        for name, flow in known.items():
            print(f"{name}: {flow['description']}")
        if not known:
            print("no flows yet; `/factory setup` adds them")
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


def cmd_start(a):
    if active_id():
        raise Refused(f"run {active_id()} is still active. Use `resume` to continue it or `abort` to close it.")
    check_guarded(a.session)
    prof = profile()
    request = load(request_file(a.session), {})
    mode = choose_mode(a.mode, request)
    ships = mode in ("commit", "push")
    if ships and not has_git():
        raise Refused(f"--{mode} needs a git repository. Tell the user, or start with `--mode local`.")
    remote = push_remote() if mode == "push" else None
    flow_names = choose_flows([*request.get("flows", []), *a.flows.split(",")] if a.flows else request.get("flows", []), mode)
    log_names = choose_logs(flow_names) if a.logs or request.get("logs") else []
    if mode != "read-only":
        try:
            sync_flow_section()
        except FlowProblem as e:  # a broken flow nobody asked for must not stop the work
            print(f"note: CLAUDE.md was not updated. {e}")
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
    (d / "CLAUDE.md.before").write_text(CLAUDE_MD.read_text() if CLAUDE_MD.exists() else "")
    save(d / "state.json", {
        "id": rid, "title": a.title, "mode": mode, "remote": remote, "start_fingerprint": fingerprint(), "session": a.session or "", "started": now(), "phase": "intake",
        "round": 0, "max_rounds": prof.get("max_repair_rounds", 3), "baseline": base,
        "dirty_at_start": dirty, "dirty_state": {f: file_state(f) for f in dirty},
        "profile_hash": digest(PROFILE), "requirements_hash": None, "baseline_checks": None, "plan_ok": False, "evals_hash": None,
        "flows": {"names": flow_names, "hash": flows_digest(flow_names), "done": None},
        "logs": {"names": log_names, "record": None, "skipped": False} if log_names else None,
        "design": {"checked": None, "review": None, "review_requested": False, "sent_back": 0, "approved": None},
        "tasks": {}, "records": {}, "checks": None, "evals": None, "amendments": [], "waiting": None})
    write_atomic(d / "session", a.session or "")
    write_atomic(ACTIVE, rid)
    request_file(a.session).unlink(missing_ok=True)
    Run().log("start", title=a.title, mode=mode)
    print(f"run {rid} started. Mode {mode}: {MODE_MEANS[mode]}. Files go in .factory/runs/{rid}/")
    if flow_names:
        print(f"Personalised tests in this run: {', '.join(flow_names)}")
    print(next_step(Run()))


def cmd_checks(a):
    prof, r = profile(), Run()
    r.check_frozen()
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
    r.save()
    print(f"Code: {res['fingerprint']}")
    r.log("checks", baseline=a.baseline, failed=[c["name"] for c in results if not c["pass"]])


def cmd_diff(a):
    """The whole change, new files included. Works with and without git."""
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


def execute_evals(r, tag):
    before, results = fingerprint(), []
    for e in r.evals():
        if e.get("type", "command") != "command":
            continue
        log = r.dir / "logs" / f"eval-{tag}-{e['id']}.log"
        code, secs = run_cmd(e["run"].replace("{RUN}", r.rel), e.get("timeout", 300), log)
        ok = code == e.get("expect_exit", 0)
        results.append({"id": e["id"], "category": e["category"], "pass": ok, "exit": code, "seconds": secs})
    return {"fingerprint": fingerprint(), "at": now(), "results": results, "tree_changed": fingerprint() != before}


def cmd_run_evals(a):
    r = Run()
    if not r.s["plan_ok"]:
        raise Refused("the plan and evals are not accepted yet")
    r.check_frozen()
    res = execute_evals(r, f"r{r.s['round']}")
    for e in res["results"]:
        print(f"{'PASS' if e['pass'] else 'FAIL'}  {e['id']}  [{e['category']}]  exit {e['exit']}")
        if not e["pass"]:
            print("      " + tail(r.dir / "logs" / f"eval-r{r.s['round']}-{e['id']}.log").replace("\n", "\n      "))
    if res["tree_changed"]:
        print("FAIL  an eval changed source files")
    r.s["evals"] = res
    r.save()
    rub = [e["id"] for e in r.evals() if e.get("type") == "rubric"]
    if rub:
        print("Rubric evals to grade by reading and running the code: " + ", ".join(rub))
    print(f"Code: {res['fingerprint']}")
    r.log("evals", failed=[e["id"] for e in res["results"] if not e["pass"]])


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
    options = design.get("options")
    if not isinstance(options, list) or not options or not all(isinstance(option, dict) for option in options):
        return problems + ["design.json needs `options`, a list of the realistic designs"]
    for option in options:
        tradeoffs = option.get("tradeoffs")
        missing = [key for key in TRADEOFFS if not (isinstance(tradeoffs, dict) and tradeoffs.get(key))]
        if not option.get("name") or not option.get("summary") or missing:
            problems.append(f"option {option.get('name')!r} needs a name, a summary and tradeoffs for {', '.join(TRADEOFFS)}")
    if design.get("recommended") not in [option.get("name") for option in options]:
        problems.append("`recommended` must be the name of one of the options")
    if len(options) == 1 and not design.get("single_option_reason"):
        problems.append("with one option, say in `single_option_reason` why no other is realistic")
    unknown = [trigger for trigger in design.get("review_triggers") or [] if trigger not in REVIEW_TRIGGERS]
    if unknown:
        problems.append(f"unknown review_triggers {unknown}; use {', '.join(REVIEW_TRIGGERS)}")
    return problems


def approval_question(r):
    """The exact words the approval hook looks for, tied to this version of the design."""
    return f"Approve this design? [design {r.design_hash()}]"


def design_page(r):
    """What the user approves, built from design.json so nothing is left out or added on the way."""
    design, review = load_design(r), r.design_review()
    lines = [f"# Design: {r.s['title']}", "", design["problem"], "", "## Options"]
    for option in design["options"]:
        lines += ["", f"### {option['name']}" + (" (recommended)" if option["name"] == design["recommended"] else ""),
                  "", option["summary"], ""]
        lines += [f"- **{key.replace('_', ' ').capitalize()}:** {value}" for key, value in option["tradeoffs"].items()]
    if len(design["options"]) == 1:
        lines += ["", f"Only one realistic option: {design['single_option_reason']}"]
    lines += ["", "## Why this one", "", design["reason"], "", "## Shared interfaces", "", design["contracts"],
              "", "## Files", ""] + [f"- `{path}`" for path in design["files"]]
    lines += ["", "## Risks", ""] + ([f"- {risk}" for risk in design["risks"]] or ["None named"])
    lines += ["", "## How it will be tested", "", design["test_approach"], "", "## Principal engineer review", ""]
    triggers = "; ".join(REVIEW_TRIGGERS[trigger] for trigger in design["review_triggers"]) or "you asked for it"
    if not review:
        lines += ["Not run: nothing in the design called for it. You can ask for one."]
    elif review["verdict"] == "PASS":
        lines += [f"Passed. Reason for the review: {triggers}."]
    else:
        report = (r.dir / "design-review" / "report.md").read_text(encoding="utf-8")
        lines += ["**Not settled. The principal engineer still disagrees, so this is your decision:**", "",
                  re.sub(r"^Design:.*\n?", "", report, flags=re.M).strip()]
    return "\n".join(lines) + "\n"


def cmd_design_ok(a):
    r = Run()
    r.check_builds()
    problems = design_problems(load_design(r))
    if not criteria(r):
        problems.append("requirements.md has no acceptance criteria yet")
    if problems:
        raise Refused("design rejected:\n  - " + "\n  - ".join(problems))
    state, last_review = r.s["design"], r.s["design"]["review"]
    if last_review and last_review["verdict"] == "FAIL" and last_review["design"] == state["checked"]:
        state["sent_back"] += 1
    state["checked"] = r.design_hash()
    r.save()
    r.log("design_ok", design=state["checked"], triggers=load_design(r)["review_triggers"])
    print(f"design accepted for approval: {state['checked']}")


def cmd_design(a):
    r = Run()
    if not r.design_checked():
        raise Refused("there is no checked design yet. Run `factory.py next`.")
    page = design_page(r)
    write_atomic(r.dir / "design.md", page)
    print(page)
    print(f"Also in {r.rel}/design.md")


def cmd_request_review(a):
    r = Run()
    r.s["design"]["review_requested"] = True
    r.save()
    print(next_step(r))


def record_design_review(r, verdict):
    if not r.design_checked():
        raise Refused("the design is not checked yet; factory-orchestrator runs `design-ok` first")
    design = r.design_hash()
    require_current_report(r, "design-review", "Design", design)
    r.s["design"]["review"] = {"design": design, "verdict": verdict, "at": now()}
    r.save()
    r.log("verdict", who="design-review", verdict=verdict, design=design)
    print(f"design review: {verdict} recorded for design {design}")


def approve_design(r):
    """Called by hooks only, on the user's own answer. Returns what to tell Claude."""
    if not r.design_checked():
        return "The design changed or is not finished, so there is nothing to approve yet. Run `factory.py next`."
    if r.design_review_due():
        return "The principal engineer has not reviewed this design yet, so it can't be approved. Run `factory.py next`."
    r.s["design"]["approved"], r.s["waiting"] = r.design_hash(), None
    r.save()
    r.log("design_approved", design=r.design_hash())
    return f"The user approved design {r.design_hash()}. It is recorded. Run `factory.py next`."


def cmd_plan_ok(a):
    r, errs = Run(), []
    r.check_builds()
    r.check_design_approved()
    acs, tasks, evals = criteria(r), r.tasks(), r.evals()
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
            if g.startswith("/") or ".." in g.split("/") or excluded(g.rstrip("/*")) or g in ("*", "**", "**/*"):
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
        if e.get("type", "command") not in ("command", "rubric"):
            errs.append(f"eval {e.get('id')}: type must be command or rubric")
        elif not e.get("run" if e.get("type", "command") == "command" else "question"):
            errs.append(f"eval {e.get('id')}: a command eval needs `run`, a rubric eval needs `question`")
    for c in CATEGORIES:
        if not any(e.get("category") == c and e.get("type", "command") == "command" for e in evals):
            errs.append(f"no command eval in category {c}")
    for ac in acs:
        if not any(ac in e.get("covers", []) for e in evals):
            errs.append(f"{ac} is not covered by any eval")
        if not any(ac in t.get("covers", []) for t in tasks):
            errs.append(f"{ac} is not covered by any task")
    if errs:
        raise Refused("plan rejected:\n  - " + "\n  - ".join(errs))
    if r.s["evals_hash"]:
        r.check_frozen()
        if all(r.status(t["id"]) == "done" for t in tasks):
            raise Refused("this is a repair round: add at least one new task to plan.json for the findings")
    else:
        res = execute_evals(r, "before")
        passing = [e["id"] for e in res["results"] if e["pass"]]
        if res["tree_changed"]:
            raise Refused("an eval changed source files; evals must leave the repo as they found it")
        if len(passing) == len(res["results"]) and not r.plan().get("behavior_preserving"):
            raise Refused("every eval already passes before any code is written, so they can't show that the "
                          "work was done. Fix them, or for a pure refactor set \"behavior_preserving\": \"why\" in plan.json.")
        r.s["evals_before"] = res["results"]
        r.s["evals_hash"] = r.evals_hash()
        r.s["requirements_hash"] = digest(r.dir / "requirements.md")
        r.s["eval_ids"] = eids
        print(f"evals frozen. Passing before the work (they guard existing behavior): {', '.join(passing) or 'none'}")
    r.s["plan_ok"], r.s["phase"] = True, "build"
    r.save()
    r.log("plan_ok", tasks=ids)
    print(f"plan accepted: {len(tasks)} tasks, {len(evals)} evals")


def cmd_amend(a):
    r = Run()
    if not r.s["evals_hash"]:
        raise Refused("evals are not frozen yet; just edit them")
    gone = set(r.s["eval_ids"]) - {e["id"] for e in r.evals()}
    if gone:
        raise Refused(f"evals can be corrected but not removed: {', '.join(sorted(gone))}")
    r.s["evals_hash"], r.s["evals"] = r.evals_hash(), None
    r.s["eval_ids"] = [e["id"] for e in r.evals()]
    r.s["records"].pop("judge", None)
    r.s["amendments"].append({"at": now(), "round": r.s["round"], "reason": a.reason})
    r.save()
    r.log("amend_evals", reason=a.reason)
    print("evals re-frozen; the change will be shown to the user in the report")


def cmd_wave(a):
    r = Run()
    r.check_builds()
    if not r.s["plan_ok"]:
        raise Refused("the plan is not accepted yet")
    r.check_design_approved()
    if r.in_progress():
        raise Refused("still in progress: " + ", ".join(t["id"] for t in r.in_progress()))
    picked, cap = [], profile().get("max_parallel_workers", 3)
    for t in r.tasks():
        if r.status(t["id"]) != "todo" or len(picked) >= cap:
            continue
        if any(r.status(d) != "done" for d in t.get("depends_on", [])):
            continue
        if any(overlap(t["files"], p["files"]) for p in picked):
            continue
        picked.append(t)
    if not picked:
        raise Refused("no task is ready")
    for t in picked:
        r.s["tasks"][t["id"]] = "in_progress"
    r.save()
    r.log("wave", tasks=[t["id"] for t in picked])
    print("Launch one factory-worker per task, all in one message:")
    for t in picked:
        print(f"  {t['id']}: {t['title']}  (owns {', '.join(t['files'])})")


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
    print(next_step(r))


def cmd_record(a):
    r = Run()
    if a.who == "design-review":
        record_design_review(r, a.verdict)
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
        else:
            judge_gate(r, fp)
    text = (rep / "report.md").read_text()
    (rep / f"report-round{r.s['round']}.md").write_text(text)
    r.s["records"][a.who] = {"verdict": a.verdict, "fingerprint": fp, "round": r.s["round"], "at": now()}
    r.save()
    r.log("verdict", who=a.who, verdict=a.verdict, round=r.s["round"])
    print(f"{a.who}: {a.verdict} recorded for code {fp}")


def require_current_report(r, who, label, expected):
    """A report counts only for what it names, so one from an earlier state can't be reused."""
    path = r.dir / who / "report.md"
    if not path.exists():
        raise Refused(f"write your report to {r.rel}/{who}/report.md first")
    if not re.search(rf"^{label}:\s*`?{expected}`?\s*$", path.read_text(encoding="utf-8"), re.M):
        raise Refused(f"{r.rel}/{who}/report.md is not about the current state. Check it again, then put "
                      f"`{label}: {expected}` on a line of its own in the report.")


def judge_gate(r, fp):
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
    for e in r.evals():
        if e.get("type", "command") == "command":
            if not ran.get(e["id"]):
                bad.append(f"eval {e['id']} {'failed' if e['id'] in ran else 'was not run'}")
        elif not (rub.get(e["id"], {}).get("pass") is True and rub[e["id"]].get("evidence")):
            bad.append(f"rubric {e['id']} not passed with evidence in grades.json")
    for ac in criteria(r):
        if not (req.get(ac, {}).get("met") is True and req[ac].get("evidence")):
            bad.append(f"{ac} not marked met with evidence in grades.json")
    if bad:
        raise Refused("PASS refused:\n  - " + "\n  - ".join(bad))


def split_rules(text):
    if text.count(RULES_START) != 1 or text.count(RULES_END) != 1:
        return None
    a, rest = text.split(RULES_START)
    if RULES_END not in rest:
        return None
    mid, b = rest.split(RULES_END)
    return a, mid, b


def check_memory(r):
    cur = split_rules(CLAUDE_MD.read_text() if CLAUDE_MD.exists() else "")
    if not cur:
        raise Refused(f"CLAUDE.md must hold {RULES_START} and {RULES_END} exactly once, in that order")
    old = split_rules((r.dir / "CLAUDE.md.before").read_text())
    if old and (old[0], old[2]) != (cur[0], cur[2]):
        raise Refused("only the text between the factory rules markers may change; restore the rest")
    rules = [x for x in cur[1].splitlines() if x.strip().startswith("- ")]
    if len(rules) > 40:
        raise Refused(f"{len(rules)} learned rules; merge or drop until there are 40 or fewer")
    if not (r.dir / "memory" / "report.md").exists():
        raise Refused(f"write {r.rel}/memory/report.md first (root causes, and which rules you added or why none)")


def cmd_rework(a):
    r = Run()
    r.check_builds()
    failed = [w for w in ("verifier", "judge") if (r.record(w) or {}).get("verdict") == "FAIL"]
    if (r.log_record() or {}).get("verdict") == "FAIL":
        failed.append("log-checker")
    if not failed and not a.reason:
        raise Refused("nothing has failed on the current code; pass --reason if a worker is blocked")
    if r.s["round"] >= r.s["max_rounds"]:
        raise Refused(f"all {r.s['max_rounds']} repair rounds are used. Run factory-memory, then `abort --reason ...`.")
    r.s["round"] += 1
    r.s["plan_ok"], r.s["phase"] = False, "repair"
    for t in r.in_progress():
        r.s["tasks"][t["id"]] = "todo"
    r.s["last_failure"] = a.reason or "FAIL from " + " and ".join(failed)
    r.save()
    r.log("rework", round=r.s["round"], reason=r.s["last_failure"])
    print(next_step(r))


def cmd_wait(a):
    r = Run()
    r.s["waiting"] = a.question
    r.save()
    r.log("needs_input", question=a.question)
    print("paused. Ask the user now; run `resume` once they answer.")


def cmd_resume(a):
    r = Run()
    if a.session:
        check_guarded(a.session)
    r.s["waiting"] = None
    if a.session:
        r.s["session"] = a.session
        write_atomic(r.dir / "session", a.session)
    r.save()
    print(next_step(r))


def report(r, headline):
    files = changed_files()
    ev = {e["id"]: e for e in (r.s["evals"] or {}).get("results", [])}
    before = {e["id"]: e["pass"] for e in r.s.get("evals_before", [])}
    g = {x.get("id"): x for x in load_records(r.dir / "judge" / "grades.json", "rubric")}
    mark = lambda ok: "pass" if ok else "FAIL" if ok is False else "not run"
    L = [f"# {r.s['title']}", "", headline, "", f"- Run: `{r.id}`", f"- Repair rounds used: {r.s['round']}",
         f"- Mode: {r.mode}", f"- Code fingerprint: `{fingerprint()}`",
         "- " + (f"Started on branch: `{r.s['baseline']['branch']}`" + ("" if r.mode in ("commit", "push") else ", nothing committed or pushed")
                  if has_git() else "This folder has no git. See the change with `python3 .factory/factory.py diff`"), "",
         "## Files changed", ""] + [f"- `{f}`" + (" (already changed before the run)" if f in r.s["dirty_at_start"] else "") for f in files]
    if r.s["design"]["approved"]:
        L += ["", "## Design", "", f"{load_design(r).get('recommended')}, approved by you" +
              (f"; principal engineer review: {r.design_review()['verdict']}" if r.design_review() else "; not reviewed by the principal engineer")
              + f". Details: {r.rel}/design.json"]
    L += ["", "## Checks", ""] + [f"- {c['name']}: {mark(c['pass'])}" for c in (r.s["checks"] or {}).get("results", [])]
    was = [c["name"] for c in (r.s["baseline_checks"] or {}).get("results", []) if not c["pass"]]
    if was:
        L += ["", "Already failing before the run: " + ", ".join(was)]
    L += flow_report(r)
    if r.mode == "read-only":
        return L + ["", "## Findings", "", f"In {r.rel}/verifier/report.md"]
    L += ["", "## Evals", "", "| Eval | Category | Before | After |", "|---|---|---|---|"]
    for e in r.evals():
        if e.get("type", "command") == "command":
            L.append(f"| {e['id']} | {e['category']} | {mark(before.get(e['id']))} | {mark(ev.get(e['id'], {}).get('pass'))} |")
        else:
            L.append(f"| {e['id']} (rubric) | {e['category']} | - | {mark(g.get(e['id'], {}).get('pass'))} |")
    if r.s["amendments"]:
        L += ["", "## Evals corrected during the run", ""] + [f"- Round {x['round']}: {x['reason']}" for x in r.s["amendments"]]
    old = split_rules((r.dir / "CLAUDE.md.before").read_text())
    cur = split_rules(CLAUDE_MD.read_text()) if CLAUDE_MD.exists() else None
    new = [x for x in (cur[1] if cur else "").splitlines() if x.startswith("- ") and x not in (old[1] if old else "")]
    return L + ["", "## Rules added to CLAUDE.md", ""] + (new or ["None"])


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
    if git("status", "--porcelain", "--", "CLAUDE.md"):
        lines += ["`CLAUDE.md` has uncommitted changes, such as learned rules. They are left for you."]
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


def cmd_finish(a):
    r = Run()
    r.check_untouched()
    r.check_frozen()
    if r.mode == "read-only":
        r.check_unchanged()
        if not r.record("verifier"):
            raise Refused("factory-verifier has not recorded its report yet")
        r.check_logs()
        close(r, "done", report(r, "**Read-only run finished. Nothing in the repo changed.**"))
        return
    r.check_design_approved()
    left = [t["id"] for t in r.tasks() if r.status(t["id"]) != "done"]
    if left or not r.s["plan_ok"]:
        raise Refused("tasks not finished: " + ", ".join(left))
    for who in ("verifier", "judge"):
        if (r.record(who) or {}).get("verdict") != "PASS":
            raise Refused(f"{who} has not passed the code as it is now")
    if broken_checks(r):
        raise Refused("checks fail: " + ", ".join(broken_checks(r)))
    judge_gate(r, fingerprint())
    if (r.s["records"].get("memory") or {}).get("round") != r.s["round"]:
        raise Refused("factory-memory has not run for this round")
    check_memory(r)
    lines = report(r, "**Verified and judged. Ready for your review.**")
    if r.mode in ("commit", "push"):
        lines += ["", "## Commit and push", ""] + ship(r, changed_files())
    close(r, "done", lines)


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


def log_step(r):
    if r.logs_due() == "check":
        return "launch factory-log-checker, because the user asked for the logs"
    return (f"the logs are unavailable, see {r.rel}/log-check/report.md. Tell the user why, then ask with AskUserQuestion, using "
            f"exactly the question \"{logs_question(r)}\" and the options `Go on without logs`, `Try again` and `Stop`")


def design_step(r):
    """What is still needed before the user has approved the design, or None."""
    state, folder = r.s["design"], r.rel
    if r.design_approved():
        return None
    if not r.design_checked():
        what = "revise" if (r.dir / "design.json").exists() else "write"
        return f"launch factory-orchestrator to {what} {folder}/design.json from {folder}/requirements.md and run `design-ok`"
    if r.design_review_due():
        return "launch factory-principal-engineer to review the design"
    review = r.design_review()
    if review and review["verdict"] == "FAIL" and not state["sent_back"]:
        return (f"launch factory-orchestrator to answer {folder}/design-review/report.md in design.json and run `design-ok`")
    return ("run `python3 .factory/factory.py design`, show the user that page, then ask with AskUserQuestion, using exactly "
            f"the question \"{approval_question(r)}\" and the options `Approve`, `Change it`, `Principal engineer review` "
            "and `Stop`")


def next_step(r):
    """The one thing the conductor should do now. Safe to call at any time."""
    s, d = r.s, r.rel
    head = f"[factory {r.id} | round {s['round']}/{s['max_rounds']}] NEXT: "
    if s["waiting"]:
        return head + f"waiting for the user: {s['waiting']}. After the answer, run `resume`."
    if not criteria(r):
        return head + f"collect the requirements and write {d}/requirements.md with criteria as `- AC1: ...`"
    if not s["baseline_checks"]:
        return head + "run `python3 .factory/factory.py checks --baseline`"
    flows_due = f"; it also runs the personalised tests the user asked for: {', '.join(s['flows']['names'])}" if s["flows"]["names"] else ""
    if r.mode == "read-only":
        if not r.record("verifier"):
            return head + "launch factory-verifier for a read-only run" + flows_due
        if r.logs_due():
            return head + log_step(r)
        return head + "run `python3 .factory/factory.py finish` and give the user the findings"
    if design_step(r):
        return head + design_step(r)
    if not s["plan_ok"]:
        if s["round"]:
            return head + (f"launch factory-orchestrator to add repair tasks to {d}/plan.json. Reason: "
                           f"{s.get('last_failure')}. Findings: {d}/verifier/report.md, {d}/judge/report.md")
        return head + f"launch factory-orchestrator to write {d}/plan.json and {d}/evals.json for the approved design"
    if r.in_progress():
        return head + ("workers own " + ", ".join(t["id"] for t in r.in_progress()) +
                       ". When a worker reports it finished, run `task-done <id>`; if it is blocked, `rework --reason ...`")
    if any(r.status(t["id"]) != "done" for t in r.tasks()):
        return head + "run `python3 .factory/factory.py wave` and launch the workers it lists"
    spent = s["round"] >= s["max_rounds"]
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
            return head + f"launch factory-{who}" + (flows_due if who == "verifier" else "")
        if rec["verdict"] == "FAIL":
            if not spent:
                return head + "run `python3 .factory/factory.py rework`"
            if (s["records"].get("memory") or {}).get("round") != s["round"]:
                return head + "repair rounds are used up. Launch factory-memory, then abort"
            return head + "run `python3 .factory/factory.py abort --reason \"...\"` and tell the user what still fails"
    if (s["records"].get("memory") or {}).get("round") != s["round"]:
        return head + "launch factory-memory"
    return head + "run `python3 .factory/factory.py finish` and give the user its summary"


def cmd_next(a):
    print(next_step(Run()))


def cmd_status(a):
    if active_id():
        r = Run()
        print(next_step(r))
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

GIT_READ = {"status", "diff", "log", "show", "rev-parse", "ls-files", "ls-tree", "blame", "grep", "describe",
            "cat-file", "merge-base", "rev-list", "shortlog", "for-each-ref", "check-ignore", "diff-tree",
            "diff-index", "name-rev", "show-ref", "whatchanged", "archive", "version", "--version", "help"}
# Tools of the desktop app that only draw its progress list and next-step box.
APP_DISPLAY_TOOLS = {"mcp__ccd_turn__update_plan", "mcp__ccd_turn__wrap_up"}
SHIP = re.compile(
    r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:publish|version|unpublish|deprecate)\b|\bgh\s+(?:pr|release|repo|workflow|api|issue)\b"
    r"(?!\s+(?:view|list|status|diff|checks)\b)|\b(?:docker|podman)\s+push\b|\bterraform\s+(?:apply|destroy|import)\b"
    r"|\bkubectl\s+(?!get\b|describe\b|logs\b|version\b|config\b)\w+|\bhelm\s+(?:install|upgrade|uninstall|rollback)\b"
    r"|\bmvnw?\b[^;&|]*\b(?:deploy|release:\w+)\b|\bgradlew?\b[^;&|]*\bpublish\w*|\bcargo\s+publish\b|\btwine\s+upload\b")
GIT = re.compile(r"(?:^|[\s;&|()`\"'/{])git((?:\s+(?:-[Cc]\s+(?:\"[^\"]*\"|'[^']*'|\S+)|--?[\w-]+(?:=\S+)?))*)\s+([\w-]+)([^;&|\n)]*)")
READ_VERBS = {"get", "list", "search", "fetch", "lookup", "read", "query", "find", "describe", "view", "resolve"}
VENDORS = {"jsm", "jira", "confluence", "github", "gitlab", "slack", "grafana", "linear", "notion", "atlassian", "sentry"}
STAGES = {"design-ok": "factory-orchestrator", "plan-ok": "factory-orchestrator", "amend-evals": "factory-orchestrator",
          "record design-review": "factory-principal-engineer", "record verifier": "factory-verifier",
          "run-flows": "factory-verifier", "record logs": "factory-log-checker", "record judge": "factory-judge", "record memory": "factory-memory"}
CONDUCTOR = {"start", "request-review", "wave", "task-done", "rework", "needs-input", "resume", "finish", "abort", "init"}


def mcp_reads(tool):
    words = [w.lower() for w in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+", tool.split("__")[-1])]
    while words and words[0] in VENDORS:
        words = words[1:]
    return bool(words) and words[0] in READ_VERBS


def git_problem(cmd):
    for m in GIT.finditer(cmd):
        sub, rest = m.group(2), m.group(3).strip()
        if sub in GIT_READ:
            if re.search(r"(?:^|\s)(?:--output\b|-O\b)", rest) or (sub == "archive" and re.search(r"(?:^|\s)-o", rest)):
                return "git " + sub + " --output"
            continue
        if sub == "branch" and re.fullmatch(r"(?:--show-current|-a|-r|-v+|--list.*)?", rest):
            continue
        if sub == "worktree" and rest.startswith("list"):
            continue
        if sub == "stash" and rest.split(" ")[0] in ("list", "show"):
            continue
        return "git " + sub
    return None


def rel_to_root(p, cwd):
    q = Path(p).expanduser()
    q = Path(os.path.realpath(q if q.is_absolute() else Path(cwd or ROOT) / q))
    try:
        return q.relative_to(ROOT).as_posix()
    except ValueError:
        return None


def in_temp(p):
    q = os.path.realpath(os.path.expanduser(p))
    temps = {os.path.realpath(x) for x in ("/tmp", "/private/tmp", tempfile.gettempdir())}
    return any(q.startswith(t + "/") for t in temps)


# Credentials the database client reads by itself. No agent needs to see them.
CREDENTIAL_FILES = re.compile(r"\.pgpass\b|\bPGPASS(?:FILE|WORD)\b|\.pg_service\.conf\b|\.my\.cnf\b")
# A client run directly on this machine; one inside a container (`docker exec db psql`) is the repo's own test database.
DATABASE_CLIENT = re.compile(r"(?:^|[;&|({`\n]\s*|\b(?:sudo|env|time|xargs)\s+|-c\s+[\"'])(?:\w+=\S*\s+)*(?:\S*/)?"
                             r"(?:psql|pg_dump|pg_restore|pg_dumpall|createdb|dropdb|mysql|mysqldump|mongosh|sqlcmd)\b(?!\.|/)")
SQL_WRITE = re.compile(r"\b(?:insert\s+into|update\s+\S+\s+set|delete\s+from|merge\s+into|truncate\s+\w|"
                       r"(?:drop|alter|create)\s+(?:table|schema|database|index|view|role|user|function)|grant\s+\w+\s+on)\b", re.I)


REPORT_FILE = re.compile(r">{1,2}\s*[\"']?([^\s\"';|&<>]+\.(?:md|json|jsonl|txt|csv))\b")
HEREDOC = re.compile(r"<<(-?)\s*([\"']?)(\w+)\2")


def without_report_text(command):
    """The command without text it only saves with `cat > report.md <<END`, which isn't run.

    Anything that could run the text keeps it: a pipe, a script file, a file used again in the same
    command, or shell substitution inside the text.
    """
    kept, lines = [], command.split("\n")
    while lines:
        line = lines.pop(0)
        kept.append(line)
        start, target = HEREDOC.search(line), REPORT_FILE.search(line)
        if not start or not target or line.count("<<") > 1 or "|" in line or not re.search(r"(?:^|[;&]\s*)cat\b[^;&]*$", line[:start.start()]):
            continue
        strip_tabs, quote, end = start.groups()
        length = next((i for i, text in enumerate(lines) if (text.lstrip("\t") if strip_tabs else text) == end), None)
        if length is None:
            continue
        text, after = "\n".join(lines[:length]), "\n".join(kept[:-1] + lines[length + 1:])
        if (quote or not re.search(r"\$\(|`", text)) and Path(target.group(1)).name not in after:
            lines = lines[length + 1:]
    return "\n".join(kept)


# The engine, its settings and run state, and what Claude Code loads: agents, skills and hooks.
FACTORY_FILE = re.compile(
    r"(?:^|/)\.factory(?:/(?:\*+|factory\.py|flows(?:\.py|/.*)?|local\.json|profile\.json|attach\.sh|runs(?:/(?:\*+|ACTIVE|(?:requests|guarded)(?:/.*)?)?)?)?)?$"
    r"|(?:^|/)\.claude(?:/(?:\*+|(?:settings|agents|skills)[^/]*(?:/.*)?)?)?$"
    r"|^(?:\$\{?\w+\}?/)?state\.json$|\.factory/runs/.*state\.json$")
CHANGES_ALL_ARGUMENTS = {"rm", "mv", "rmdir", "unlink", "truncate", "chmod", "chown", "touch", "tee", "shred", "dd"}
CHANGES_LAST_ARGUMENT = {"cp", "ln", "install", "rsync"}


def written_paths(command):
    """The paths a shell command names as something it changes, as far as its text shows."""
    for name, value in re.findall(r"(?:^|[\s;&])(\w+)=(\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|]+)", command):
        command = re.sub(rf"\$\{{{name}\}}|\${name}\b", lambda _: value.strip("\"'"), command)
    command = re.sub(r"\$\((?:pwd|git rev-parse --show-toplevel)\)|`pwd`", ".", command)
    paths = re.findall(r">{1,2}\|?\s*[\"']?([^\s\"';|&<>()]+)", command)
    for part in re.split(r"[;\n|&(){}`]+", command):
        try:
            words = shlex.split(part)
        except ValueError:  # a quote that spans a separator
            words = part.replace("'", " ").replace('"', " ").split()
        while words and (words[0] in ("sudo", "env", "xargs", "command", "then", "do", "else") or re.match(r"\w+=", words[0])):
            words.pop(0)
        if not words:
            continue
        program, arguments = Path(words[0]).name, [word for word in words[1:] if not word.startswith("-")]
        if program in CHANGES_ALL_ARGUMENTS or (
                program in ("sed", "perl", "ruby") and any(re.match(r"-\w*i|--in-place", word) for word in words[1:])):
            paths += [word.partition("of=")[2] or word for word in arguments]
        elif program in CHANGES_LAST_ARGUMENT:
            paths += arguments[-1:]
        elif program == "find" and re.search(r"-delete\b|-exec\s+rm\b", part):
            paths += arguments[:1]
        elif program in ("sh", "bash", "zsh", "eval"):
            paths += written_paths(" ".join(arguments))
    return paths


def writes_sql(inputs):
    """Whether a connector call carries SQL that changes data, whatever the tool is called."""
    return any(isinstance(value, str) and SQL_WRITE.search(value) for value in inputs.values())


def judge_call(data, r):
    """Reason to deny this tool call, or None."""
    tool, inp = data.get("tool_name", ""), data.get("tool_input") or {}
    who = data.get("agent_type") if data.get("agent_id") else None
    cwd = data.get("cwd")
    rundir = (r.rel + "/") if r else None

    if tool in APP_DISPLAY_TOOLS:
        return None
    if tool.startswith("mcp__"):
        if not mcp_reads(tool):
            return (f"{tool} may change something outside this repo. During a factory run connectors are read-only. "
                    "Put what you wanted to do in the final summary for the user.")
        if writes_sql(inp):
            return "this query changes data. During a factory run connectors are read-only."
        return None

    if tool in ("Bash", "PowerShell"):
        cmd = without_report_text(inp.get("command", ""))
        g = git_problem(cmd)
        if g:
            return (f"`{g}` is off during a factory run. Leave the changes in the working tree: the user takes it from "
                    "there, or `finish` commits them if the user chose that. Read-only git (status, diff, log, show) works.")
        if SHIP.search(cmd):
            return "publishing, releasing and deploying are off during a factory run; the user does those."
        if CREDENTIAL_FILES.search(cmd):
            return "stored database credentials are off limits. `run-flows` uses them without showing them."
        if DATABASE_CLIENT.search(cmd):
            return ("agents don't connect to databases directly during a factory run. Use the repo's own tests, or "
                    "`run-flows` if the user asked for personalised tests.")
        for m in re.finditer(r"factory\.py[\"']?\s+([\w-]+)(?:\s+([\w-]+))?", cmd):
            key = m.group(1) if m.group(1) != "record" else f"record {m.group(2)}"
            if key in STAGES and who != STAGES[key]:
                return f"only {STAGES[key]} may run `factory.py {key}`. Launch that agent."
            if key in CONDUCTOR and who:
                return f"only the main session may run `factory.py {key}`. Report back instead."
            if key == "run-evals" and who == "factory-worker":
                return "workers don't see or run the evals; work from the task and the acceptance criteria."
        if who == "factory-worker" and re.search(r"\.factory/runs\S*(?:evals|judge|logs)|\.factory/?(?:\s|$|\*)", cmd):
            return "workers don't see the evals; work from the task and the acceptance criteria."
        protected = [path for path in written_paths(cmd) if FACTORY_FILE.search(path)]
        if protected:
            return f"the factory's own files can't be changed during a run: {', '.join(protected)}"
        return None

    if tool == "AskUserQuestion":
        return "only the user answers questions; leave `answers` out." if inp.get("answers") else None

    path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path") or ""
    rel = rel_to_root(path, cwd) if path else ""

    if tool in ("Read", "Grep", "Glob"):
        if CREDENTIAL_FILES.search(str(path)):
            return "stored database credentials are off limits."
        if who == "factory-worker" and rel is not None and (rel + "/").startswith(".factory/"):
            if not (tool == "Read" and re.fullmatch(r"\.factory/(?:profile\.json|runs/[^/]+/(?:requirements\.md|design\.json|plan\.json|verifier/report[^/]*\.md))", rel)):
                return "workers don't see the evals; read requirements.md, plan.json or the verifier report."
        return None

    if tool in ("Edit", "Write", "NotebookEdit"):
        if rel is None:
            target = Path(os.path.realpath(Path(path).expanduser()))
            other_checkout = any(folder in target.parents for folder in checkouts())
            return None if in_temp(path) and not other_checkout else f"{path} is outside this run's folder."
        if not r:
            return "there is no active factory run, so factory agents can't write."
        sub = rel[len(rundir):] if rel.startswith(rundir) else None
        if sub == "state.json":
            return "state.json is written by factory.py only."
        if who == "factory-worker":
            globs = [g for t in r.in_progress() for g in t["files"]]
            if owns(globs, rel):
                return None
            return (f"{rel} is not owned by a task in this wave (owned: {', '.join(globs) or 'nothing'}). If the task "
                    "can't be done without it, stop and report BLOCKED with the file and the reason.")
        if who == "factory-memory":
            ok = rel == "CLAUDE.md" or (sub or "").startswith("memory/")
        elif who == "factory-orchestrator":
            ok = sub in ("design.json", "plan.json", "evals.json") or (sub or "").startswith("evals/")
            if ok and sub != "design.json" and not r.design_approved():
                return ("the user approves the design before the plan and evals are written. Finish design.json, "
                        "run `design-ok` and report back.")
        elif who == "factory-log-checker":
            ok = (sub or "").startswith("log-check/")
        elif who == "factory-principal-engineer":
            ok = (sub or "").startswith("design-review/")
        elif who in ("factory-verifier", "factory-judge"):
            ok = (sub or "").startswith(who.split("-")[1] + "/")
        elif who is None:
            ok = sub == "requirements.md"
        else:
            ok = False
        if not ok:
            return f"{who or 'the main session'} doesn't write {rel} during a factory run. Hand it to the agent whose job it is."
    return None


def hook_on_damaged_run(a, data, problem):
    """Unreadable run state fails closed for the factory's own calls and leaves every other session alone."""
    session_file = RUNS / active_id() / "session"
    session = session_file.read_text().strip() if session_file.exists() else ""
    ours = str(data.get("agent_type") or "").startswith("factory-") and bool(data.get("agent_id"))
    if a.event != "pre" or not (ours or (session and session == data.get("session_id"))):
        return
    command = (data.get("tool_input") or {}).get("command", "")
    if re.fullmatch(r"python3 \.factory/factory\.py abort --force --reason (?:\"[^\"`$]*\"|'[^']*'|[\w-]+)", command.strip()):
        return
    raise Refused(f"{problem}\nTell the user. To close the run: `python3 .factory/factory.py abort --force --reason \"...\"`")


def hook_user_answer(data, r):
    """Record what the user picked, when the question is exactly one the engine asked for."""
    response = data.get("tool_response")
    answers = response.get("answers") if isinstance(response, dict) else None
    if isinstance(answers, dict) and answers.get(approval_question(r)) == "Approve":
        return approve_design(r)
    if isinstance(answers, dict) and answers.get(logs_question(r)) == "Go on without logs":
        return skip_logs(r)
    return None


def hook_user_command(data, r):
    """Act on what the user typed after /factory. Claude Code sends this only for commands a person enters."""
    text = (data.get("command_args") or "").strip()
    if text == "approve":
        return approve_design(r) if r else "There is no active factory run to approve."
    if text == "skip-logs":
        return skip_logs(r) if r else "There is no active factory run."
    if not text or text.split()[0] in COMMANDS:
        return None
    request = parse_request(text)
    save(request_file(data.get("session_id")), {**request, "at": now()})
    note = f"The user chose mode `{request['mode']}`: {MODE_MEANS[request['mode']]}. `start` applies it."
    if request["flows"]:
        note += f" Personalised tests asked for: {', '.join(request['flows'])}."
    if request["logs"]:
        note += " A log check was asked for."
    if request["ignored"]:
        note += (f" {', '.join(request['ignored'])} appears inside the request, so it was read as part of the work. "
                 "If the user may have meant it as an option, tell them options go before the request.")
    return note


def forges_user_choice(data):
    """Whether a tool call would write what only a hook may record: the user's mode and approval."""
    tool_input = data.get("tool_input") or {}
    target = tool_input.get("command", "") if data.get("tool_name") in ("Bash", "PowerShell") else (
        tool_input.get("file_path", "") if data.get("tool_name") in ("Edit", "Write", "NotebookEdit") else "")
    return bool(re.search(r"factory\.py[\"']?\s+hook\b|\.factory/runs/(?:requests|guarded)\b", target))


def checkouts():
    """This folder and every other worktree of the same repo."""
    git_folder, others = ROOT / ".git", []
    if git_folder.is_file():  # a linked worktree or a submodule: "gitdir: <folder>"
        git_folder = (ROOT / git_folder.read_text().partition("gitdir:")[2].strip()).resolve()
        if git_folder.parent.name == "worktrees":
            git_folder = git_folder.parent.parent
            others.append(git_folder.parent)
    others += [Path(file.read_text().strip()).parent for file in git_folder.glob("worktrees/*/gitdir")]
    return [ROOT] + [folder.resolve() for folder in others if (folder / ".factory/factory.py").is_file()]


def checkout_of(data):
    """The checkout a hook call is about.

    Claude Code may run the hooks of a worktree session from the main folder. The run is then found by
    its session, and before there is a run by the folder the session works in.
    """
    known, working_in = checkouts(), Path(os.path.realpath(data.get("cwd") or ROOT))
    here = next((folder for folder in (working_in, *working_in.parents) if folder in known), ROOT)
    for folder in (here, *known):
        active = folder / ".factory/runs/ACTIVE"
        run_id = active.read_text().strip() if active.exists() else ""
        session = folder / ".factory/runs" / run_id / "session"
        if run_id and session.exists() and session.read_text().strip() == data.get("session_id"):
            return folder
    return here


def pass_to(folder, event, text):
    """Let the engine of another checkout answer, since it wrote the run state there."""
    done = subprocess.run([sys.executable, str(folder / ".factory/factory.py"), "hook", event], input=text, text=True,
                          capture_output=True, cwd=folder, env=dict(os.environ, FACTORY_HOOK_PASSED_ON="1"))
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    sys.exit(done.returncode)


def note_guarded(data):
    """Leave proof for `start` and `resume` that hooks are watching this session."""
    command = (data.get("tool_input") or {}).get("command", "") if data.get("tool_name") in ("Bash", "PowerShell") else ""
    if re.search(r"factory\.py[\"']?\s+(?:start|resume)\b", command) and not data.get("agent_id"):
        write_atomic(GUARDED / request_file(data.get("session_id")).name, now())


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": "[factory] " + reason}}))


def cmd_hook(a):
    text = sys.stdin.read()
    data = json.loads(text)
    folder = ROOT if os.environ.get("FACTORY_HOOK_PASSED_ON") else checkout_of(data)
    if folder != ROOT:
        pass_to(folder, a.event, text)
    if a.event == "pre" and forges_user_choice(data):
        deny("hooks are called by Claude Code only; they carry the user's own choices.")
        return
    if a.event == "pre":
        note_guarded(data)
    try:
        r = Run() if active_id() else None
    except Refused as e:
        hook_on_damaged_run(a, data, e)
        return
    ours = str(data.get("agent_type") or "").startswith("factory-") and bool(data.get("agent_id"))
    if a.event == "command":
        try:
            note = hook_user_command(data, r)
        except Refused as e:
            print(json.dumps({"decision": "block", "reason": f"[factory] {e}"}))
            return
        if note:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptExpansion", "additionalContext": "[factory] " + note}}))
        return
    # Another session in the same repo is left alone.
    mine = bool(r) and (not r.s["session"] or r.s["session"] == data.get("session_id"))
    if not (ours or mine):
        return
    if a.event == "pre":
        why = judge_call(data, r)
        if why:
            deny(why)
    elif a.event == "post" and mine and not ours:
        note = hook_user_answer(data, r)
        if note:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "[factory] " + note}}))
    elif a.event == "stop" and mine:
        busy = any(t.get("status") in ("running", "pending", "in_progress") for t in data.get("background_tasks") or [])
        if not r.s["waiting"] and not busy:
            print(json.dumps({"decision": "block", "reason": next_step(r) +
                              "\nIf only the user can unblock this, run `python3 .factory/factory.py needs-input \"question\"` and ask."}))
    elif a.event == "subagent-stop" and r and not data.get("stop_hook_active"):
        who = data.get("agent_type", "")
        need = {"factory-orchestrator": (r.s["plan_ok"], "plan-ok") if r.design_approved() else (r.design_checked(), "design-ok"),
                "factory-principal-engineer": (bool(r.design_review()), "record design-review PASS|FAIL"),
                "factory-log-checker": (bool(r.log_record()), "record logs PASS|FAIL|UNAVAILABLE"),
                "factory-verifier": (bool(r.record("verifier")), "record verifier PASS|FAIL"),
                "factory-judge": (bool(r.record("judge")), "record judge PASS|FAIL"),
                "factory-memory": ((r.s["records"].get("memory") or {}).get("round") == r.s["round"], "record memory")}
        if who in need and not need[who][0]:
            print(json.dumps({"decision": "block", "reason": f"[factory] Your result isn't recorded. Finish, then run "
                              f"`python3 .factory/factory.py {need[who][1]}`. If you can't, say exactly why."}))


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
    add("start", cmd_start, "start a run", (["title"], {}), (["--session"], {"default": ""}),
        (["--allow-dirty"], {"action": "store_true"}),
        (["--mode"], {"choices": MODES, "help": "go less far than the user's typed option allows"}),
        (["--flows"], {"default": "", "help": "personalised tests the user asked for: names with commas, or all"}),
        (["--logs"], {"action": "store_true", "help": "the user asked to check the logs of those tests"}))
    add("next", cmd_next, "print the next step")
    add("status", cmd_status, "show the run and its tasks")
    add("checks", cmd_checks, "run the repo's own checks", (["--baseline"], {"action": "store_true"}),
        (["--accept-failing"], {"action": "store_true"}))
    add("diff", cmd_diff, "show every change against the baseline", (["--names"], {"action": "store_true"}))
    add("design-ok", cmd_design_ok, "validate the design before review and approval")
    add("design", cmd_design, "print the design for the user to approve")
    add("request-review", cmd_request_review, "have the principal engineer review the design")
    add("plan-ok", cmd_plan_ok, "validate the plan and freeze the evals")
    add("amend-evals", cmd_amend, "correct a wrong eval, on the record", reason)
    add("wave", cmd_wave, "claim the next tasks that can run in parallel")
    add("task-done", cmd_task_done, "mark tasks finished", (["ids"], {"nargs": "+"}))
    add("run-evals", cmd_run_evals, "run every command eval")
    add("record", cmd_record, "record a verdict", (["who"], {"choices": ["design-review", "verifier", "logs", "judge", "memory"]}),
        (["verdict"], {"nargs": "?", "choices": ["PASS", "FAIL", "UNAVAILABLE"]}))
    add("rework", cmd_rework, "open a repair round", (["--reason"], {"default": ""}))
    add("needs-input", cmd_wait, "pause for the user", (["question"], {}))
    add("resume", cmd_resume, "continue a run", (["--session"], {"default": ""}))
    add("flow", cmd_flow, "personalised tests, outside a run", (["action"], {"choices": ["list", "sync", "databases", "run"]}),
        (["names"], {"nargs": "*"}))
    add("run-flows", cmd_run_flows, "run the personalised tests the user asked for in this run")
    add("finish", cmd_finish, "final gate and report")
    add("abort", cmd_abort, "stop the run, leave the code", reason,
        (["--force"], {"action": "store_true", "help": "close a run whose own files are damaged"}))
    add("hook", cmd_hook, "called by Claude Code", (["event"], {"choices": ["pre", "post", "command", "stop", "subagent-stop"]}))
    a = p.parse_args()
    if a.cmd == "record" and a.who != "memory" and not a.verdict:
        p.error(f"record {a.who} needs PASS or FAIL")
    if a.cmd == "record" and a.verdict == "UNAVAILABLE" and a.who != "logs":
        p.error("only logs can be UNAVAILABLE")
    try:
        a.fn(a)
    except (Refused, FlowProblem) as e:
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
