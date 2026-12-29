# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Claude Code: what its hooks send and expect back, and the files it loads."""
import datetime as dt
import json
import os
import re

from .event import KINDS, Event

KEY = "claude"
NAME = "Claude Code"
FOLDER = ".claude"
# What it loads from the project: settings with the hooks, agents and skills.
OWN_FILES = re.compile(r"(?:^|/)\.claude(?:/(?:\*+|(?:settings|agents|skills|plugins)[^/]*(?:/.*)?)?)?$|(?:^|/)plugins/(?:cache|data)/")
ASK_WITH = "AskUserQuestion"
RULES_FILES = ("CLAUDE.md", "AGENTS.md")
WORDS = {"command": "/factory", "arguments": "$ARGUMENTS", "session": "${CLAUDE_SESSION_ID}",
         "engine": "python3 .factory/factory.py", "reference": ".factory/README.md", "agent": "factory-",
         "approve_checks": "Run `.factory/attach.sh .` so the new checks are pre-approved.",
         "rules_file": f"`{RULES_FILES[0]}`", "load_connectors": ", loading them with ToolSearch if needed",
         "restart": "if you have the `CronCreate` tool (load it with ToolSearch if needed), schedule one job that recurs every hour at an odd "
                    "minute, with the prompt `If the factory run stands still, go on with it: run the engine's next. If agents are working, reply "
                    "with one word.` It restarts the run after a usage limit. Delete it with `CronDelete` when the run ends, or while you wait for the user."}

PLUGIN = "factory"  # the plugin's name, which Claude Code puts before its agents and command
PLUGIN_FOLDER = "${CLAUDE_PLUGIN_ROOT}"  # Claude Code fills this in when it loads the plugin
PLUGIN_MODELS = ("opus", "sonnet", "haiku", "fable")  # what a launch can ask for; a plugin's agent files are the same everywhere


def plugin_words(kit=PLUGIN_FOLDER):
    """The words for agents and messages that come from the plugin in the folder `kit`.

    Its command is `/factory:factory`, and Claude Code takes plain `/factory` for it unless the project has its own.
    """
    return {**WORDS, "engine": f'python3 "{kit}/plugin/factory.py"', "reference": f"{kit}/.factory/README.md",
            "agent": f"{PLUGIN}:",
            "approve_checks": f'Run `python3 "{kit}/plugin/factory.py" keep-settings`, so that every worktree of this repo has them.',
            "rules_file": f"the project's rules file (`rules_file` in `.factory/profile.json`, else `{RULES_FILES[0]}`)"}


ACTIONS = {"Bash": "shell", "PowerShell": "shell", "Read": "read", "Grep": "search", "Glob": "search",
           "Edit": "edit", "Write": "edit", "NotebookEdit": "edit", ASK_WITH: "question", "Agent": "launch", "Task": "launch",
           # The desktop app's own tools for its progress list and next-step box.
           "mcp__ccd_turn__update_plan": "display", "mcp__ccd_turn__wrap_up": "display",
           # Keeps this Mac from sleeping while the session works. It asks the user itself.
           "mcp__ccd_host__request_keep_awake": "display"}
# `opus` is always the latest Opus, the strongest model that every plan with Opus includes.
MODELS = {"strongest": "opus", "session": "inherit", "light": "sonnet"}
MODEL_NAME = re.compile(r"(?:opus|sonnet|haiku|fable)(?:\[1m\])?|inherit|[\w.:/-]*(?:claude|anthropic)[\w.:/-]*(?:\[1m\])?|arn:[\w.:/-]+")
TOOLS = {"report": "tools: Read, Grep, Glob, Bash, Write", "edit": "tools: Read, Grep, Glob, Edit, Write, Bash",
         "connectors": "disallowedTools: Edit, NotebookEdit, Agent"}  # without `tools` an agent also gets the connectors
HOOK_NAMES = {"before_tool": "PreToolUse", "after_question": "PostToolUse", "user_command": "UserPromptExpansion",
              "turn_start": "UserPromptSubmit"}


def read_event(name, text):
    """The Event for one hook call. `name` is the word the installed hook passes to the engine."""
    data = json.loads(text)
    tool_name, inputs = data.get("tool_name", ""), data.get("tool_input") or {}
    action = ACTIONS.get(tool_name) or ("connector" if tool_name.startswith("mcp__") else "other")
    response = data.get("tool_response")
    answers = response.get("answers") if isinstance(response, dict) else None
    background = data.get("background_tasks") or []
    agent = data.get("agent_type")
    return Event(
        kind=KINDS[name],
        session=data.get("session_id"),
        working_folder=data.get("cwd"),
        agent=own_name(agent) if agent else agent,
        from_agent=bool(data.get("agent_id")),
        action=action,
        tool_name=tool_name,
        command=inputs.get("command", "") if action == "shell" else "",
        paths=(inputs.get("file_path") or inputs.get("notebook_path") or inputs.get("path") or "",)
        if action in ("read", "search", "edit") else (),
        operation=tool_name.split("__")[-1] if action == "connector" else "",
        inputs=inputs,
        answers=answers if isinstance(answers, dict) else {},
        typed=((data.get("prompt") if KINDS[name] == "turn_start" else data.get("command_args")) or "").strip(),
        busy=any(task.get("status") in ("running", "pending", "in_progress") for task in background),
        models=models_used(data) if KINDS[name] == "agent_stop" else (),
        agent_id=data.get("agent_id"),
        transcript=data.get("agent_transcript_path") if KINDS[name] == "agent_stop" else data.get("transcript_path"),
        held_before=bool(data.get("stop_hook_active")),
        only_planning=data.get("permission_mode") == "plan")


CONNECTOR_EXAMPLE = "mcp__chat__post_message"


def connector_service(tool_name):
    """The service a connector's tool belongs to, or None when the name is not that of one tool of a connector."""
    name = re.fullmatch(r"(mcp__[\w-]+)__[\w-]+", tool_name)
    return name.group(1) if name else None


def own_name(agent):
    """The engine's name for an agent, which has the plugin's name in front when it comes from there."""
    return "factory-" + agent[len(PLUGIN) + 1:] if agent.startswith(PLUGIN + ":") else agent


def launched_agent(event):
    return own_name(str(event.inputs.get("subagent_type") or "")) if event.action == "launch" else None


def model_messages(path, since=None):
    """The model's messages in a transcript by id, from a moment on. One message can fill several lines.

    The format isn't promised to stay, so a line that looks different is skipped and never guessed at.
    """
    messages = {}
    try:
        with open(os.path.expanduser(path or ""), encoding="utf-8", errors="replace") as transcript:
            for line in transcript:
                if '"model"' not in line or '"assistant"' not in line:
                    continue
                try:
                    row = json.loads(line)
                    if since and dt.datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")) < since:
                        continue
                    messages[row["message"].get("id", len(messages))] = row["message"]
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    except OSError:
        pass
    # Claude Code marks messages it wrote itself, such as an error, with a model name like <synthetic>.
    return [message for message in messages.values() if isinstance(message.get("model"), str) and not message["model"].startswith("<")]


def models_used(data):
    """Every model in the agent's own transcript, plus the one newer versions name in the hook input."""
    models = [data["model"]] if data.get("model") else []
    models += [message["model"] for message in model_messages(data.get("agent_transcript_path"))]
    return tuple(dict.fromkeys(model.partition("[")[0] for model in models))


# What a cached token costs to read again, as a part of the model's input price. https://platform.claude.com/docs/en/about-claude/pricing
CACHE_READ = ((re.compile(r"(?:opus|sonnet)-5-[56]"), 0.05), (re.compile(r"(?:fable|mythos)-5-[12]"), 0.025), (re.compile(""), 0.1))


def weighted(message):
    """The tokens of one message, counted as plain input tokens of the same model at usual price ratios."""
    usage = message["usage"]
    written, kept = usage.get("cache_creation_input_tokens") or 0, usage.get("cache_creation")
    for_an_hour = (kept.get("ephemeral_1h_input_tokens") or 0) if isinstance(kept, dict) else 0
    read = next(price for model, price in CACHE_READ if model.search(message["model"]))
    return ((usage.get("input_tokens") or 0) + 1.25 * (written - for_an_hour) + 2 * for_an_hour
            + read * (usage.get("cache_read_input_tokens") or 0) + 5 * (usage.get("output_tokens") or 0))


def read_usage(path, since=None):
    """Tokens by kind and their weighted sum, or None when the transcript doesn't say."""
    messages = [message for message in model_messages(path, since) if isinstance(message.get("usage"), dict)]
    records = [message["usage"] for message in messages]

    def total(*names):
        return sum(record.get(name) or 0 for record in records for name in names)
    return {"calls": len(records), "output": total("output_tokens"), "reread": total("cache_read_input_tokens"),
            "new_input": total("input_tokens", "cache_creation_input_tokens"),
            "weighted": round(sum(map(weighted, messages)))} if records else None


def read_context(path):
    """How many tokens the session held at its last message, or None. The next message reads them all again."""
    used = [message["usage"] for message in model_messages(path) if isinstance(message.get("usage"), dict)]
    return sum(used[-1].get(name) or 0 for name in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")) if used else None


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


def allow_call(inputs=None):
    """Let a call through without asking the user, with other inputs if given. Claude Code's own deny rules still count."""
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                              **({"updatedInput": inputs} if inputs else {})}})


def add_note(kind, note):
    """Tell the main session something, next to the event it belongs to."""
    return json.dumps({"hookSpecificOutput": {"hookEventName": HOOK_NAMES[kind], "additionalContext": note}})


def hold(reason):
    """Stop a typed command from running, or an agent from finishing."""
    return json.dumps({"decision": "block", "reason": reason})


def with_header(source, lines, command="generate"):
    """A Markdown file with a YAML header. Claude Code silently skips a file whose header it can't read."""
    note = f"# Generated from {source.origin}. Edit that file and run `python3 .factory/factory.py {command}`."
    return "\n".join(["---", note, *lines, "---", ""]) + source.body


def agent_file(role, model, skills=(), plugin=False):
    header = role.header
    lines = [f"name: {role.name}", f"description: {header['description']}", TOOLS[header["access"]], f"model: {model}"]
    lines += [f"effort: {header['effort']}"] if "effort" in header else []
    lines += [f"skills: [{', '.join(skills)}]"] if skills else []
    lines += [] if plugin else ["permissionMode: acceptEdits"]  # ignored in a plugin; its hook approves edits instead
    lines += [f"color: {header['color']}"] if "color" in header else []
    if plugin:
        name = role.name[len("factory-"):]
        return f"plugin/agents/{name}.md", with_header(role, [f"name: {name}", *lines[1:]], "generate --plugin")
    return f"{FOLDER}/agents/{role.name}.md", with_header(role, lines)


def model_edited_in(text):
    """The model line of an agent file from before these files were generated, when editing it was the way to choose."""
    model = re.search(r"^model: *(\S+) *$", text.split("\n---\n", 1)[0], re.M)
    return model.group(1) if model and "# Generated from" not in text else None


def skill_file(skill, plugin=False):
    lines = [f"name: {skill.name}", f"description: {skill.header['description']}", f"argument-hint: {skill.header['options']}",
             "disable-model-invocation: true"]
    if plugin:
        return f"plugin/skills/{skill.name}/SKILL.md", with_header(skill, lines, "generate --plugin")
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
