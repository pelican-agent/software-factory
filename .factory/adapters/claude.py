# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Claude Code: what its hooks send, and what they expect back."""
import json
import re

from .event import KINDS, Event

NAME = "Claude Code"
FOLDER = ".claude"
# What it loads from the project: settings with the hooks, agents and skills.
OWN_FILES = re.compile(r"(?:^|/)\.claude(?:/(?:\*+|(?:settings|agents|skills)[^/]*(?:/.*)?)?)?$")
ASK_WITH = "AskUserQuestion"

ACTIONS = {"Bash": "shell", "PowerShell": "shell", "Read": "read", "Grep": "search", "Glob": "search",
           "Edit": "edit", "Write": "edit", "NotebookEdit": "edit", ASK_WITH: "question",
           # The desktop app's own tools for its progress list and next-step box.
           "mcp__ccd_turn__update_plan": "display", "mcp__ccd_turn__wrap_up": "display"}
HOOK_NAMES = {"before_tool": "PreToolUse", "after_question": "PostToolUse", "user_command": "UserPromptExpansion"}


def read_event(name, text):
    """The Event for one hook call. `name` is the word the installed hook passes to the engine."""
    data = json.loads(text)
    tool_name, inputs = data.get("tool_name", ""), data.get("tool_input") or {}
    action = ACTIONS.get(tool_name) or ("connector" if tool_name.startswith("mcp__") else "other")
    response = data.get("tool_response")
    answers = response.get("answers") if isinstance(response, dict) else None
    background = data.get("background_tasks") or []
    return Event(
        kind=KINDS[name],
        session=data.get("session_id"),
        working_folder=data.get("cwd"),
        agent=data.get("agent_type"),
        from_agent=bool(data.get("agent_id")),
        action=action,
        tool_name=tool_name,
        command=inputs.get("command", "") if action == "shell" else "",
        paths=(inputs.get("file_path") or inputs.get("notebook_path") or inputs.get("path") or "",)
        if action in ("read", "search", "edit") else (),
        operation=tool_name.split("__")[-1] if action == "connector" else "",
        inputs=inputs,
        answers=answers if isinstance(answers, dict) else {},
        typed=(data.get("command_args") or "").strip(),
        busy=any(task.get("status") in ("running", "pending", "in_progress") for task in background),
        held_before=bool(data.get("stop_hook_active")))


def refuse_call(reason):
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": reason}})


def add_note(kind, note):
    """Tell the main session something, next to the event it belongs to."""
    return json.dumps({"hookSpecificOutput": {"hookEventName": HOOK_NAMES[kind], "additionalContext": note}})


def hold(reason):
    """Stop a typed command from running, or an agent from finishing."""
    return json.dumps({"decision": "block", "reason": reason})
