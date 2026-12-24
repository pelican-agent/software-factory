#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Runs the engine for the project the user works in, when the factory is installed as a Claude Code plugin.

An attached copy of the factory works on the project it sits in. The plugin sits elsewhere and serves every
project, so this finds the project first: for a command from the current folder, for a hook from its session.
"""
import io
import json
import os
import re
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / ".factory"))

import check_python  # noqa: E402

if __name__ == "__main__":
    check_python.use_recent_python()  # without one, no run can have started
import paths  # noqa: E402
from adapters import tool  # noqa: E402

tool.WORDS.update(tool.plugin_words(KIT))
import guard  # noqa: E402

OWN_COPY = "this project has its own copy of the factory, which goes before the plugin. Type `/factory`, without a prefix."


def session_note(session):
    """Where a hook notes which project a session runs the factory in. `hook.sh` looks for these files by name."""
    if not re.fullmatch(r"[\w-]+", session or ""):
        raise ValueError(f"unexpected session id {session!r}")
    return Path(os.environ["CLAUDE_PLUGIN_DATA"]) / "sessions" / session


def runs_here(project, session):
    runs = project / ".factory/runs"
    try:
        return (runs / (runs / "ACTIVE").read_text().strip() / "session").read_text().strip() == session
    except OSError:
        return False


def project_of_event(event):
    """The project of the session's run, wherever the session is now; without a run, the folder it is in."""
    note = session_note(event.session)
    noted = Path(note.read_text()) if note.exists() else None
    if noted and runs_here(noted, event.session):
        return noted
    project = paths.project_of(event.working_folder or os.getcwd())
    if project and event.kind == "before_tool" and guard.starts_run(event):
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(str(project))
    return project


def main():
    hook = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "hook" else None
    event = None
    if hook:
        text = sys.stdin.read()
        sys.stdin = io.StringIO(text)
        event = tool.read_event(hook, text)
    project = project_of_event(event) if event else paths.project_of(os.getcwd())
    if project and (project / ".factory/factory.py").is_file():
        if not event:
            sys.exit("factory: " + OWN_COPY)
        if event.kind == "user_command" and ":" in json.loads(text)["command_name"]:  # the plugin's own command
            print(tool.hold("[factory] " + OWN_COPY))
        return
    if not project:
        if not event:
            sys.exit("factory: open a project folder first; this is not one")
        return
    paths.work_on(project)
    import factory
    factory.main()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # A call that starts a run or belongs to one must not go through unchecked.
        print(f"factory plugin failed: {type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(2 if sys.argv[1:3] == ["hook", "pre"] else 1)
