# Version 2.0: one factory, several coding agents

Status: **proposal**, nothing is built yet. Work happens on `feature/v2.0` and reaches `main` only when 2.0 is ready.

## Goal

The same factory, with the same guarantees, in Claude Code and Codex CLI, built so that a third tool is a small addition.

**Not in 2.0:** other tools, mixing two tools in one run, Windows, a web interface, new factory features.

## Is it too specific to Claude Code?

At the edges, yes. At its core, no. About 50 of the engine's 1,900 lines name Claude Code or its tools, and `flows.py` has none. The state machine, gates, evals, checks, modes and shipping don't care which tool runs the agents.

| Tied to Claude Code today | Where | In 2.0 |
|---|---|---|
| Hook input and output, tool names (`Bash`, `Edit`, `mcp__...`) | `factory.py`, hooks section | One adapter per tool |
| Approval by clicking (`AskUserQuestion`) | `next_step`, `hook_user_answer` | Typed approval everywhere, clicking as an extra |
| Agent files with `model: opus`, `permissionMode` | `.claude/agents/` | Generated from neutral role files |
| The `/factory` skill | `.claude/skills/` | Generated from one source |
| `CLAUDE.md` for learned rules | `factory.py`, `attach.sh`, memory agent | A rules file setting: `CLAUDE.md` or `AGENTS.md` |
| `.claude/settings.json` | `attach.sh` | Each adapter installs its own settings |

## What Codex CLI offers

| The factory needs | Claude Code | Codex CLI | Source |
|---|---|---|---|
| Block a tool call before it runs | yes | yes, same reply format | [hooks] |
| Know which agent is acting | `agent_id`, `agent_type` | the same fields, optional | [schema]; the docs don't mention it |
| See what the user typed | `UserPromptExpansion` | `UserPromptSubmit`, whole prompt | [hooks] |
| Keep an agent going until it has recorded its result | `SubagentStop` | `SubagentStop` | [hooks] |
| Own agents, in parallel | `.claude/agents/*.md` | `.codex/agents/*.toml` | [subagents] |
| A command to start it | `/factory` | `$factory`, from `.agents/skills/` | [skills] |
| Record a clicked answer | yes | not documented | use typed approval |

Codex also protects `.git` from writes in its own sandbox. That is stronger than our pattern matching, but it affects shipping (see below).

## Options

| | A. Shared engine, one adapter per tool | B. The engine starts each agent as a separate command-line process | C. Shared prompts only |
|---|---|---|---|
| **How** | Each tool runs its own agents; an adapter translates its hooks | `claude -p` or `codex exec` per role, each in its own copy of the repo | `AGENTS.md` and a skill, no hooks |
| **Guarantees** | Same as today where hooks identify the agent | Strongest: a worker's copy simply has no evals in it | Lost. Everything rests on the agent's word |
| **Simplicity** | Small change to working code | A new process manager, permissions, sign-in and merging of copies | Simplest |
| **User experience** | You watch the agents in your tool | Agents run out of sight | Same as today |
| **Next tools** | Easy if hooks identify the agent, otherwise not possible | Works with almost any tool | Works with any tool |
| **Cost** | Moderate | High | Low |

**Decision: A** (agreed 2026-12-24). It keeps what makes the factory worth using, reuses the tested engine and leaves Claude Code users unaffected. C gives up the point of the project. B is the right answer for tools whose hooks can't tell agents apart, so the adapter boundary is drawn to allow it later, but nothing is built for it now.

**What we give up:** Cursor and Gemini CLI. Their documented hook data doesn't say which agent is acting, so "workers can't read the evals" can't be enforced there with A.

## Design

```text
.factory/
  factory.py            state, gates, commands          (no tool names)
  guard.py              who may do what                 (no tool names)
  flows.py              unchanged
  adapters/claude.py    Claude Code <-> neutral events, and its installer
  adapters/codex.py     Codex CLI   <-> neutral events, and its installer
  roles/*.md            one source for each agent's instructions
  skill.md              one source for the factory command
```

**Neutral event.** An adapter turns a hook call into this and turns the answer back into the tool's format:

| Field | Values |
|---|---|
| `event` | `before_tool`, `user_command`, `user_answer`, `stop`, `agent_stop` |
| `session`, `agent` | `agent` is empty for the main session |
| `action` | `shell`, `read`, `edit`, `connector`, `question`, `other` |
| `command`, `paths`, `inputs` | what the action works on; `edit` can name several files |

An action the adapter can't classify is refused for factory agents during a run. A guard that doesn't understand a call must not wave it through.

**Role files.** The instructions stay as they are. The header becomes neutral, for example `effort: high`, `tier: strong`, `access: report-only`, and each adapter maps it to models and permissions. The generated files say where they come from.

**Rules file.** Projects that use only Claude Code keep `CLAUDE.md`. With Codex, rules live in `AGENTS.md`, and `CLAUDE.md` imports it with `@AGENTS.md`, so nothing is kept twice.

**Approval.** Typing `approve` after the factory command works in both tools. Claude Code keeps the click as well.

### Codex needs care here

1. **Hooks must be trusted by the user** in `/hooks`, and again after each update. Until then they are skipped silently, so the factory would run unguarded. `start` must refuse unless a hook has reported in from this session.
2. **`finish` may not be able to commit.** The sandbox makes `.git` read-only. The user has to allow that one command; otherwise the work stays uncommitted and the report says so.
3. **Personalised tests need the network,** which the sandbox blocks by default. Same approach: ask for that one command, never for general access.
4. **One edit can touch many files.** `apply_patch` carries a patch as text, so ownership must be checked for every file in it, including moves and deletions.
5. **Agents' prompts may trigger the user-prompt hook too.** Anything with an `agent_id` must never count as the user choosing a mode or approving.
6. **Some tools bypass hooks,** such as hosted web search. The docs call hooks "a useful guardrail". Ours says the same, and the final checks don't depend on them.

## Moving from 1.x

- `attach.sh /path` updates a 1.x project and keeps its settings, runs, flows and learned rules. `/factory` and all its options stay the same.
- `attach.sh --for codex /path` or `--for claude,codex` chooses the tools. The default is what the project already uses, or Claude Code.
- `state.json` gets a version number. A run started with 1.x must be finished or aborted first, as today.
- Agent files edited by hand would be overwritten. The installer names them and stops until the user agrees.

It is 2.0 and not 1.x because the installed files and the place to customise agents change.

## Steps

Each is its own pull request into `feature/v2.0`, and `main` stays releasable throughout.

**On hold: everything that needs Codex** (0b, 4, the Codex part of 5, and 6), because nobody on the project has access yet. Steps 0a and 1 to 3 go ahead without it: the split is also useful for option B, should 0b fail. 2.0 is not released before it has run in Codex.

| # | Step | Done when |
|---|---|---|
| 0a | **Prove today's version.** One real run in Claude Code | The run finishes, and what it got wrong is fixed or filed |
| 0b | **Prove Codex can work.** A small throwaway probe | The six points above, and agent identity in `PreToolUse`, are answered with recorded hook data. If identity is missing, stop and revisit option B. |
| 1 | **Split without changing behaviour:** `guard.py`, `adapters/claude.py`, neutral events | All existing tests pass unchanged; no tool names left in `factory.py` and `guard.py`, checked by a test |
| 2 | **One source for roles and the skill,** Claude files generated from it | The generated files give the same instructions as today's |
| 3 | **Rules file setting and typed approval** | Tests cover both file layouts and both ways to approve |
| 4 | **Codex adapter** | The shared guard tests pass on recorded Codex data, plus tests for points 1 to 6 |
| 5 | **Installer and move from 1.x** | Updating a real 1.x project loses nothing; running it twice changes nothing |
| 6 | **Trial and release** | A real run in each tool, in every mode; docs updated; `v2.0.0` tagged |

**Tests:** one shared set describes what every tool must block and allow. Each adapter runs it with hook data recorded from the real tool, so a third tool starts with a ready checklist.

## Risks

| Risk | What we do |
|---|---|
| Hook formats change between versions | Record the tested versions, keep sample data in the tests, refuse what can't be classified |
| Agent identity is optional in the Codex schema and undocumented | Step 0b settles it before the adapter is built |
| The prompts were tuned for Claude models | Judge by real runs in step 6; allow small per-tool additions, not copies |
| The split breaks Claude Code users | Step 1 changes no behaviour and is merged first |

## After 2.0

GitHub Copilot CLI looks like the easiest third tool: its docs say hooks can block calls and are told which subagent is acting. Cursor and Gemini CLI would need option B.

## Decisions

**Made:** option A, for Claude Code and Codex CLI. Cursor and Gemini CLI are left out of 2.0 (2026-12-24).

**Still needed:**

1. Who can run Codex CLI for steps 0b and 6? It needs a paid ChatGPT plan or an API key, or a volunteer who has one. Nothing here has been tried in Codex yet.
2. Should today's version be tagged `v1.0.0` first, so users have a stable version to stay on?

[hooks]: https://developers.openai.com/codex/hooks
[schema]: https://github.com/openai/codex/blob/main/codex-rs/hooks/schema/generated/pre-tool-use.command.input.schema.json
[subagents]: https://developers.openai.com/codex/subagents
[skills]: https://developers.openai.com/codex/skills
