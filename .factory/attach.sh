#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
# Attach the software factory to any project:
#   attach.sh                     the current folder
#   attach.sh "/path/to/repo" ...  one or more others
# Run it again to update. A project's profile.json, runs, other settings and learned rules are kept.
set -eu
src=$(cd "$(dirname "$0")/.." && pwd -P)
command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }
command -v git >/dev/null || { echo "git is required" >&2; exit 1; }
python=$(python3 "$src/.factory/check_python.py") || exit 1
[ $# -gt 0 ] || set -- .
if [ $# -gt 1 ]; then
  for p in "$@"; do "$0" "$p"; done
  exit
fi
dst=$(cd "$1" && pwd -P)
top=$(cd "$dst" && git rev-parse --show-toplevel 2>/dev/null || true)
if [ -n "$top" ] && [ "$top" != "$(cd "$HOME" && pwd -P)" ]; then
  dst=$top
else
  # Not a git repo. If the folder only wraps one project, use that project.
  dst=$(PYTHONDONTWRITEBYTECODE=1 "$python" - "$src/.factory" "$dst" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from factory import children, is_project
d = Path(sys.argv[2])
subs = [c for c in children(d) if is_project(c) or (c / ".git").exists()]
print(subs[0] if not is_project(d) and not (d / ".factory").exists() and len(subs) == 1 else d)
PY
)
fi
if [ "$src" != "$dst" ]; then
  if [ -s "$dst/.factory/runs/ACTIVE" ]; then echo "a factory run is active in $dst; finish or abort it first" >&2; exit 1; fi
  mkdir -p "$dst/.factory/adapters" "$dst/.factory/roles"
  cp "$src"/.factory/*.py "$src/.factory/attach.sh" "$src/.factory/.gitignore" "$src/.factory/README.md" "$src/.factory/skill.md" "$src/.factory/writing.md" "$dst/.factory/"
  cp "$src"/.factory/adapters/*.py "$dst/.factory/adapters/"
  cp "$src"/.factory/roles/*.md "$dst/.factory/roles/"
  keep=
else
  keep=--keep  # agent files the user has edited stay as they are
fi
"$python" "$dst/.factory/factory.py" init
"$python" "$dst/.factory/factory.py" generate $keep
"$python" - "$dst" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])

path = root / ".claude/settings.json"
cfg = json.loads(path.read_text()) if path.exists() else {}
run = 'f="$CLAUDE_PROJECT_DIR/.factory/factory.py"; [ -f "$f" ] || exit 0; exec python3 "$f" hook '
hooks = cfg.setdefault("hooks", {})
for event, arg, matcher, timeout in (
    ("PreToolUse", "pre", "^(Bash|PowerShell|Read|Grep|Glob|Edit|Write|NotebookEdit|AskUserQuestion)$|^mcp__", 20),
    ("PostToolUse", "post", "^AskUserQuestion$", 20),
    ("UserPromptExpansion", "command", "^factory$", 20),
    ("UserPromptSubmit", "prompt", None, 20),
    ("Stop", "stop", None, 30),
    ("SubagentStop", "subagent-stop", "^factory-", 30)):
    keep = [g for g in hooks.get(event, []) if ".factory/factory.py" not in json.dumps(g)]
    # This one runs on every message, so an engine that is older or broken must never stop the user from writing.
    command = run.replace("exec ", "") + arg + " 2>/dev/null || exit 0" if arg == "prompt" else run + arg
    group = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
    if matcher:
        group = {"matcher": matcher, **group}
    hooks[event] = keep + [group]
allow = cfg.setdefault("permissions", {}).setdefault("allow", [])
checks = json.loads((root / ".factory/profile.json").read_text())["checks"]
for rule in ["Bash(python3 .factory/factory.py *)"] + [f"Bash({c['run']})" for c in checks]:
    if rule not in allow:
        allow.append(rule)
path.write_text(json.dumps(cfg, indent=2) + "\n")
PY
"$python" "$dst/.factory/factory.py" rules-file
echo "attached to $dst"
[ -e "$dst/.git" ] || echo "note: no git here. The factory keeps its own baseline, but run git init before you commit or push."
echo "next: open that folder in Claude Code and run /factory setup, then /factory <what to build>"
