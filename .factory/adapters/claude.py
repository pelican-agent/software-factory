# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Claude Code: what its hooks send and expect back, and the files it loads."""
import json
import os
import re

from .event import KINDS, Event

KEY = "claude"
NAME = "Claude Code"
FOLDER = ".claude"
# What it loads from the project: settings with the hooks, agents and skills.
OWN_FILES = re.compile(r"(?:^|/)\.claude(?:/(?:\*+|(?:settings|agents|skills)[^/]*(?:/.*)?)?)?$")
ASK_WITH = "AskUserQuestion"
RULES_FILES = ("CLAUDE.md", "AGENTS.md")
WORDS = {"command": "/factory", "arguments": "$ARGUMENTS", "session": "${CLAUDE_SESSION_ID}",
         "rules_file": RULES_FILES[0], "load_connectors": ", loading them with ToolSearch if needed"}

ACTIONS = {"Bash": "shell", "PowerShell": "shell", "Read": "read", "Grep": "search", "Glob": "search",
           "Edit": "edit", "Write": "edit", "NotebookEdit": "edit", ASK_WITH: "question",
           # The desktop app's own tools for its progress list and next-step box.
           "mcp__ccd_turn__update_plan": "display", "mcp__ccd_turn__wrap_up": "display"}
# `opus` is always the latest Opus, the strongest model that every plan with Opus includes.
MODELS = {"strongest": "opus", "session": "inherit", "light": "sonnet"}
MODEL_NAME = re.compile(r"(?:opus|sonnet|haiku|fable)(?:\[1m\])?|inherit|[\w.:/-]*(?:claude|anthropic)[\w.:/-]*(?:\[1m\])?|arn:[\w.:/-]+")
TOOLS = {"report": "tools: Read, Grep, Glob, Bash, Write", "edit": "tools: Read, Grep, Glob, Edit, Write, Bash",
         "connectors": "disallowedTools: Edit, NotebookEdit, Agent"}  # without `tools` an agent also gets the connectors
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
        models=models_used(data) if KINDS[name] == "agent_stop" else (),
        held_before=bool(data.get("stop_hook_active")))


def models_used(data):
    """Every model in the agent's own transcript, plus the one newer versions name in the hook input.

    The transcript's format isn't promised to stay, so anything unexpected in it counts as not known.
    """
    models = [data.get("model")]
    try:
        with open(os.path.expanduser(data.get("agent_transcript_path") or ""), encoding="utf-8", errors="replace") as transcript:
            models += [model_in(line) for line in transcript if '"model"' in line and '"assistant"' in line]
    except OSError:
        pass
    # Claude Code marks messages it wrote itself, such as an error, with a name like <synthetic>.
    return tuple(dict.fromkeys(model.partition("[")[0] for model in models if isinstance(model, str) and not model.startswith("<")))


def model_in(transcript_line):
    try:
        return json.loads(transcript_line)["message"]["model"]
    except (ValueError, KeyError, TypeError):
        return None


def accepts_model(name):
    return bool(MODEL_NAME.fullmatch(name))


def same_model(wanted, used):
    """Whether an agent ran on what was asked for. `inherit` asks for nothing in particular."""
    return wanted == "inherit" or wanted.partition("[")[0] in used


def model_note(name):
    if name.startswith("fable") or "-fable-" in name:
        return "On some plans, Fable models are billed as extra usage. `/model` in Claude Code shows whether yours is."
    return None


def refuse_call(reason):
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": reason}})


def add_note(kind, note):
    """Tell the main session something, next to the event it belongs to."""
    return json.dumps({"hookSpecificOutput": {"hookEventName": HOOK_NAMES[kind], "additionalContext": note}})


def hold(reason):
    """Stop a typed command from running, or an agent from finishing."""
    return json.dumps({"decision": "block", "reason": reason})


def with_header(source, lines):
    """A Markdown file with a YAML header. Claude Code silently skips a file whose header it can't read."""
    note = f"# Generated from {source.origin}. Edit that file and run `python3 .factory/factory.py generate`."
    return "\n".join(["---", note, *lines, "---", ""]) + source.body


def agent_file(role, model):
    header = role.header
    lines = [f"name: {role.name}", f"description: {header['description']}", TOOLS[header["access"]], f"model: {model}"]
    lines += [f"effort: {header['effort']}"] if "effort" in header else []
    lines += ["permissionMode: acceptEdits"]
    lines += [f"color: {header['color']}"] if "color" in header else []
    return f"{FOLDER}/agents/{role.name}.md", with_header(role, lines)


def skill_file(skill):
    lines = [f"name: {skill.name}", f"description: {skill.header['description']}", f"argument-hint: {skill.header['options']}",
             "disable-model-invocation: true"]
    return f"{FOLDER}/skills/{skill.name}/SKILL.md", with_header(skill, lines)


def rules_file_in_use(root):
    """AGENTS.md when the project has only that, or a CLAUDE.md that is a link to it."""
    own, shared = (root / name for name in RULES_FILES)
    return shared.name if shared.exists() and (not own.exists() or own.samefile(shared)) else own.name


def load_rules_from(root, name):
    """Make Claude Code read the rules file. Returns what was changed, or None.

    It reads AGENTS.md by itself only in newer versions and only while there is no CLAUDE.md, so
    CLAUDE.md imports it.
    """
    own = root / RULES_FILES[0]
    if name == own.name or (own.exists() and own.samefile(root / name)):
        return None
    text = own.read_text(encoding="utf-8") if own.exists() else ""
    if re.search(rf"^@(?:\./)?{re.escape(name)}\s*$", text, re.M):
        return None
    rest = "" if text.strip() in ("", f"# {own.name}") else "\n" + text
    own.write_text(f"@{name}\n{rest}", encoding="utf-8")
    return f"{own.name} now imports {name}"
