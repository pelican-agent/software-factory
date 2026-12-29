# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Who may do what during a run.

Works on events that mean the same in every coding tool. This is a guardrail and not a sandbox: shell
commands are judged by their text.
"""
import os
import re
import shlex
from pathlib import Path

from adapters import tool
from paths import ROOT, in_kit, in_other_checkout, in_temp, owns, relative_to_root, temp_folders

GIT_READ = {"status", "diff", "log", "show", "rev-parse", "ls-files", "ls-tree", "blame", "grep", "describe",
            "cat-file", "merge-base", "rev-list", "shortlog", "for-each-ref", "check-ignore", "diff-tree",
            "diff-index", "name-rev", "show-ref", "whatchanged", "archive", "version", "--version", "help"}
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
CONDUCTOR = {"start", "request-review", "wave", "task-done", "rework", "needs-input", "resume", "next-slice", "finish", "abort", "init", "generate", "rules-file", "models", "keep-settings"}
# Agents that write nothing but their own report.
REPORT_FOLDERS = {"factory-log-checker": "log-check/", "factory-principal-engineer": "design-review/",
                  "factory-verifier": "verifier/", "factory-judge": "judge/"}


def only_reads(operation):
    """Whether a connector's call only reads, going by its name."""
    words = [word.lower() for word in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+", operation)]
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
        if sub == "remote" and re.fullmatch(r"(?:-v|--verbose|get-url\s+[\w./-]+)?(?:\s*2>(?:&1|/dev/null))?", rest):
            continue
        if sub == "stash" and rest.split(" ")[0] in ("list", "show"):
            continue
        return "git " + sub
    return None


# Credentials the database client reads by itself. No agent needs to see them.
CREDENTIAL_FILES = re.compile(r"\.pgpass\b|\bPGPASS(?:FILE|WORD)\b|\.pg_service\.conf\b|\.my\.cnf\b")
# A client run directly on this machine; one inside a container (`docker exec db psql`) is the repo's own test database.
DATABASE_CLIENT = re.compile(r"(?:^|[;&|({`\n]\s*|\b(?:sudo|env|time|xargs)\s+|-c\s+[\"'])(?:\w+=\S*\s+)*(?:\S*/)?"
                             r"(?:psql|pg_dump|pg_restore|pg_dumpall|createdb|dropdb|mysql|mysqldump|mongosh|sqlcmd)\b(?!\.|/)")
SQL_WRITE = re.compile(r"\b(?:insert\s+into|update\s+\S+\s+set|delete\s+from|merge\s+into|truncate\s+\w|"
                       r"(?:drop|alter|create)\s+(?:table|schema|database|index|view|role|user|function)|grant\s+\w+\s+on)\b", re.I)

REPORT_FILE = re.compile(r">{1,2}\s*[\"']?([^\s\"';|&<>]+\.(?:md|json|jsonl|txt|csv))\b")
PROGRAM_FILE = re.compile(r">{1,2}\s*[\"']?([^\s\"';|&<>]+\.(?:py|js|mjs|cjs|ts|tsx|jsx|sql|java|go|rs|rb|toml|ya?ml|html|css))\b")
SAVES_TEXT = re.compile(r"(?:^|[;&]\s*)cat\b[^;&]*<<")
HEREDOC = re.compile(r"<<(-?)\s*([\"']?)(\w+)\2")


def without_report_text(command):
    """The command without text it only saves with `cat > report.md <<END`, which isn't run.

    Anything that could run the text keeps it: a pipe, a script file, a file used again in the same
    command, or shell substitution inside the text.
    """
    def only_saved(line, text, rest):
        target = REPORT_FILE.search(line)
        return target and SAVES_TEXT.search(line) and Path(target.group(1)).name not in rest
    return without_text(command, only_saved)


def without_program_text(command):
    """The command without programs it writes or runs in a language that is not shell, such as a Python script.

    A database client named inside one is a word in a text. The shell doesn't run it.
    """
    def not_shell(line, text, rest):
        if text.startswith("#!"):
            return False
        target = PROGRAM_FILE.search(line)
        if target and SAVES_TEXT.search(line):
            name = re.escape(Path(target.group(1)).name)
            return not re.search(rf"(?:\b(?:sh|bash|zsh|source|eval)\b|(?:^|[\s;&])\.\s)[^\n;&|]*{name}", rest)
        return bool(re.search(r"(?:^|[;&]\s*)(?:\S*/)?(?:uv run (?:\S+ )*?)?(?:python[\d.]*|node)\b[^;&|]*<<", line))
    return without_text(command, not_shell)


SEARCH = re.compile(r"(?:^|(?<=[;&|(\n]))\s*(?:\S*/)?(?:[efu]?grep|rg|ag)\b(?:\s+(?:'[^']*'|\"[^\"`$]*\"|[^\s;&|()<>`\"'$]+|\$\{?\w+\}?))+")
LISTING = re.compile(r"(?:^|(?<=[;&\n]))\s*ls\b[^;&|\n`()<>]*(?:2>/dev/null\s*)?(?=$|[;&\n]|\|\s*(?:head|tail|sort|wc)\b[^;&|\n<>]*(?:$|[;&\n]))")


def without_searched_words(command):
    """The command without the quoted words it searches for. `grep 'psql'` looks for a word and runs nothing."""
    return SEARCH.sub(lambda search: search.group() if "--pre" in search.group() else re.sub(r"'[^']*'|\"[^\"]*\"", "x", search.group()), command)


def without_text(command, removable):
    """The command without the here-documents that `removable(first line, text, rest of the command)` accepts."""
    kept, lines = [], command.split("\n")
    while lines:
        line = lines.pop(0)
        kept.append(line)
        start = HEREDOC.search(line)
        if not start or line.count("<<") > 1 or "|" in line:
            continue
        strip_tabs, quote, end = start.groups()
        length = next((i for i, text in enumerate(lines) if (text.lstrip("\t") if strip_tabs else text) == end), None)
        if length is None:
            continue
        same_line = re.sub(r">{1,2}\s*(?:\"[^\"]*\"|'[^']*'|[^\s;&|]+)", "", line[start.end():])  # `cat <<E > file` names the file here
        text, rest = "\n".join(lines[:length]), "\n".join(kept[:-1] + [same_line] + lines[length + 1:])
        if (quote or not re.search(r"\$\(|`", text)) and removable(line, text, rest):
            lines = lines[length + 1:]
    return "\n".join(kept)


def with_values(command):
    """The command with the shell variables filled in that it sets itself, except those it sets more than once."""
    found = re.findall(r"(?:^|[\s;&])(\w+)=(\$\(mktemp [^()]*\)|\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|]+)", command)
    for name, value in found:
        if [other for other, _ in found].count(name) == 1:
            command = re.sub(rf"\$\{{{name}\}}|\${name}\b", lambda _: value.strip("\"'"), command)
    return command


# What a command says to leave out, such as `rsync --exclude .factory` or `find . -not -path './.factory/*'`.
LEFT_OUT = re.compile(r"(?:--exclude(?:-dir)?(?:=|\s+)|(?:-not|\\?!)\s+-(?:path|name)\s+)(?:\"[^\"]*\"|'[^']*'|[^\s;&|]+)"
                      r"|-(?:path|name)\s+(?:\"[^\"]*\"|'[^']*'|[^\s;&|]+)\s+-prune\b")

POSTGRES_CLIENT = re.compile(r"(?:psql|pg_dump|pg_restore|pg_dumpall|createdb|dropdb)$")
# The value after -h, also behind other short options (-qh), after --host, or in a connection string.
DATABASE_HOST = re.compile(r"(?:(?:^|\s)(?:-\w*h\s*|--host[=\s]\s*)|\bhost=)"
                           r"(\$\(mktemp [^()]*\)[^\s\"'&]*|\"[^\"]*\"|'[^']*'|[^\s\"'&]+)")


def reaches_other_databases(command):
    """Whether a database client may connect to anything but a Postgres that was started in a new temporary folder.

    Such a server is reached through its socket in that folder. A port proves nothing: it can be a tunnel to a shared database.
    """
    command = with_values(command)
    clients = list(DATABASE_CLIENT.finditer(command))
    if clients and re.search(r"\bPG(?:HOST|HOSTADDR|SERVICE|SERVICEFILE)=|\\c(?:onnect)?\b|\b(?:hostaddr|service)=", command):
        return True
    for client in clients:
        arguments = re.match(r"(?:\"[^\"]*\"|'[^']*'|[^;&|\n\"'])*", command[client.end():]).group()
        hosts = [host.strip("\"'") for host in DATABASE_HOST.findall(arguments)]
        in_url = re.search(r"\w://[^/\s\"']", arguments)
        if not POSTGRES_CLIENT.search(client.group()) or in_url or not hosts or not all(map(is_new_temporary_folder, hosts)):
            return True
    return False


def is_new_temporary_folder(path):
    """A folder inside a temporary folder. The temporary folder itself is where a usual local Postgres has its socket."""
    made = re.match(r"\$\(mktemp (?=[^()]*-\w*d)(?:-\w+\s*)*([^\s()]*)\)", path)
    if made:
        return not made.group(1) or in_temp(made.group(1).strip("\"'"))
    return path.startswith("/") and not re.search(r"[$,]", path) and os.path.realpath(path) not in temp_folders() and in_temp(path)


# The engine, its settings and run state. The coding tool's own files are in its adapter.
FACTORY_FILE = re.compile(
    r"(?:^|/)\.factory(?:/(?:\*+|\w+\.py|(?:skill|writing)\.md|(?:adapters|roles)(?:/.*)?|flows(?:/.*)?|local\.json|profile\.json|attach\.sh"
    r"|runs(?:/(?:\*+|ACTIVE|(?:requests|guarded)(?:/.*)?)?)?)?)?$"
    r"|^(?:\$\{?\w+\}?/)?state\.json$|\.factory/runs/.*state\.json$")
WORKER_MAY_READ = re.compile(
    r"\.factory/(?:profile\.json|runs/[^/]+/(?:requirements\.md|design\.json|plan\.json|verifier/report[^/]*\.md))")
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
    """Whether a connector call carries SQL that changes data, whatever the call is named."""
    return any(isinstance(value, str) and SQL_WRITE.search(value) for value in inputs.values())


def connector_problem(event, run):
    may_post = run.s.get("progress_tools", []) if run and not event.from_agent else []
    if not only_reads(event.operation) and event.tool_name not in may_post:
        return (f"{event.tool_name} may change something outside this repo. During a factory run connectors are read-only. "
                "Put what you wanted to do in the final summary for the user.")
    if writes_sql(event.inputs):
        return "this query changes data. During a factory run connectors are read-only."
    return None


def engine_command_problem(command, actor):
    """Each step of a run belongs to one agent, so that nobody records another's result."""
    for match in re.finditer(r"factory\.py[\"']?\s+([\w-]+)(?:\s+([\w-]+))?", with_values(command)):
        step = match.group(1) if match.group(1) != "record" else f"record {match.group(2)}"
        if match.group(2) in ("--help", "-h"):
            continue
        if step in STAGES and actor != STAGES[step]:
            return f"only {STAGES[step].replace('factory-', tool.WORDS['agent'])} may run `factory.py {step}`. Launch that agent."
        if step in CONDUCTOR and actor:
            return f"only the main session may run `factory.py {step}`. Report back instead."
        if step == "run-evals" and actor == "factory-worker":
            return "workers don't see or run the evals; work from the task and the acceptance criteria."
    return None


def shell_problem(event):
    command = without_searched_words(without_report_text(event.command))
    git_command = git_problem(command)
    if git_command:
        return (f"`{git_command}` is off during a factory run. Leave the changes in the working tree: the user takes it from "
                "there, or `finish` commits them if the user chose that. Read-only git (status, diff, log, show) works.")
    if SHIP.search(command):
        return "publishing, releasing and deploying are off during a factory run; the user does those."
    if CREDENTIAL_FILES.search(command):
        return "stored database credentials are off limits. `run-flows` uses them without showing them."
    if reaches_other_databases(without_program_text(command)):
        return ("agents don't connect to databases directly during a factory run. Use the repo's own tests, or "
                "`run-flows` if the user asked for personalised tests. A throwaway Postgres of your own is fine: start it in a new "
                "folder from `mktemp -d`, with its socket there, and connect with `-h <that folder>`.")
    problem = engine_command_problem(command, event.actor)
    if problem:
        return problem
    # Names of files may be seen, their content not.
    if event.actor == "factory-worker" and re.search(r"\.factory/runs\S*(?:evals|judge|logs)|\.factory/?(?:\s|$|\*)", LEFT_OUT.sub(" ", LISTING.sub(" ", command))):
        return "workers don't see the evals; work from the task and the acceptance criteria."
    protected = [path for path in written_paths(command) if FACTORY_FILE.search(path) or tool.OWN_FILES.search(path) or in_kit(path)]
    if protected:
        return f"the factory's own files can't be changed during a run: {', '.join(protected)}"
    return None


def read_problem(event, path):
    if CREDENTIAL_FILES.search(str(path)):
        return "stored database credentials are off limits."
    rel = relative_to_root(path, event.working_folder) if path else ""
    if event.actor == "factory-worker" and rel is not None and (rel + "/").startswith(".factory/"):
        if not (event.action == "read" and WORKER_MAY_READ.fullmatch(rel)):
            return "workers don't see the evals; read requirements.md, plan.json or the verifier report."
    return None


def edit_problem(event, path, run):
    rel = relative_to_root(path, event.working_folder) if path else ""
    if rel is None:
        return None if in_temp(path) and not in_other_checkout(path) else f"{path} is outside this run's folder."
    if not run:
        return "there is no active factory run, so factory agents can't write."
    run_folder, actor = run.rel + "/", event.actor
    in_run = rel[len(run_folder):] if rel.startswith(run_folder) else None  # the path inside the run folder
    if in_run == "state.json":
        return "state.json is written by factory.py only."
    if actor == "factory-worker":
        globs = [pattern for task in run.in_progress() for pattern in task["files"]]
        if owns(globs, rel):
            return None
        return (f"{rel} is not owned by a task in this wave (owned: {', '.join(globs) or 'nothing'}). If the task "
                "can't be done without it, stop and report BLOCKED with the file and the reason.")
    if actor == "factory-memory":
        allowed = rel == run.rules_file or (in_run or "").startswith("memory/")
    elif actor == "factory-orchestrator":
        allowed = in_run in ("design.json", "plan.json", "evals.json") or (in_run or "").startswith("evals/")
        if allowed and in_run != "design.json" and not run.design_approved():
            return ("the user approves the design before the plan and evals are written. Finish design.json, "
                    "run `design-ok` and report back.")
    elif actor in REPORT_FOLDERS:
        allowed = (in_run or "").startswith(REPORT_FOLDERS[actor])
    else:
        allowed = actor is None and in_run == "requirements.md"
    if not allowed:
        return f"{actor or 'the main session'} doesn't write {rel} during a factory run. Hand it to the agent whose job it is."
    return None


def problem_with(event, run):
    """Why this tool call is refused, or None. `run` is None when a factory agent acts without a run."""
    if event.action == "connector":
        return connector_problem(event, run)
    if event.action == "shell":
        return shell_problem(event)
    if event.action == "question" and event.inputs.get("answers"):
        return "only the user answers questions; leave `answers` out."
    if event.action in ("read", "search"):
        return next(filter(None, (read_problem(event, path) for path in event.paths)), None)
    if event.action == "edit":
        return next(filter(None, (edit_problem(event, path, run) for path in event.paths)), None)
    return None


def forges_user_choice(event):
    """Whether a call would write what only a hook may record: the user's mode and approval."""
    targets = [event.command, with_values(event.command)] if event.action == "shell" else event.paths if event.action == "edit" else []
    return any(re.search(r"factory\.py[\"']?\s+hook\b|\.factory/runs/(?:requests|guarded)\b", target) for target in targets)


def starts_run(event):
    return event.action == "shell" and not event.from_agent and bool(
        re.search(r"factory\.py[\"']?\s+(?:start|resume)\b", with_values(event.command)))


def engine_call(command):
    """What a command passes to the engine, or None when it calls something else. The path may be written in several ways."""
    program, script = shlex.split(tool.WORDS["engine"])
    call = re.match(r"(\S+) +(\"[^\"$`]+\"|[^\s\"$`]+) +", command.strip())
    if not call or call.group(1) != program or os.path.realpath(ROOT / call.group(2).strip('"')) != os.path.realpath(ROOT / script):
        return None
    return command.strip()[call.end():]


def closes_damaged_run(event):
    """The one command that must work when the run's own files can't be read."""
    return bool(re.fullmatch(r"abort --force --reason (?:\"[^\"`$]*\"|'[^']*'|[\w-]+)", engine_call(event.command) or ""))


# Files that can change what runs on this machine. The user is asked about these.
PERSONAL_SETTINGS = re.compile(r"(?:^|/)\.(?:git|claude|vscode|idea|husky|devcontainer|mcp\.json)(?:/|$)")


def runs_only_the_engine(command):
    """Whether a shell command is one call of the engine and nothing else."""
    arguments = re.sub(r"\s+2>&1$", "", engine_call(command) or "")
    if not arguments or re.search(r"[$`\n]", arguments):
        return False
    try:
        words = list(shlex.shlex(arguments, posix=True, punctuation_chars=True))
    except ValueError:
        return False
    return not any(re.fullmatch(r"[();<>|&]+", word) for word in words)


def saved_file(command):
    """The file a shell command saves literal text in, when it does nothing else. Coding tools can keep agents from
    writing a report any other way."""
    saves = re.fullmatch(r"cat\s*>\s*(\"[^\"$`]+\"|[\w./-]+)\s*<<\s*'(\w+)'\n(.*\n)?\2", command.strip(), re.S)
    if not saves or f"\n{saves.group(2)}\n" in "\n" + (saves.group(3) or ""):  # the text ends earlier, and the rest would run
        return None
    return saves.group(1).strip('"')


def needs_no_question(event, run):
    """What an attached copy has pre-approved in the project's settings. A plugin can't bring those, so its hook says it."""
    if event.only_planning:
        return False
    if event.action == "shell" and runs_only_the_engine(event.command):
        return True
    paths = event.paths if event.action == "edit" else [saved_file(event.command)] if event.action == "shell" else []
    if run and paths and all(paths) and not any(edit_problem(event, path, run) for path in paths):
        inside = [relative_to_root(path, event.working_folder) for path in paths]
        return all(rel and not PERSONAL_SETTINGS.search(rel) for rel in inside)
    return False
