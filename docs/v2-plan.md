# Version 2.0: one factory, several coding agents

Status: **in progress**. Steps 1 to 3a and most of 3b are released in **1.1.0**, for Claude Code only. Version 2.0 is the one that adds Codex CLI. New work on it happens on `feature/v2.0`.

## Goal

The same factory, with the same guarantees, in Claude Code and Codex CLI, built so that a third tool is a small addition.

It should also cost noticeably less per run, without weaker checks. See [Using fewer tokens](#using-fewer-tokens).

**Not in 2.0:** other tools, mixing two tools in one run, Windows, a web interface, other new features.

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
  paths.py              worktrees and file patterns     (no tool names)
  flows.py              unchanged
  rules.py              the section in the rules file     (no tool names)
  sources.py            reads the roles and the skill    (no tool names)
  adapters/event.py     the neutral event
  adapters/claude.py    Claude Code <-> neutral events, and its installer
  adapters/codex.py     Codex CLI   <-> neutral events, and its installer
  roles/*.md            one source for each agent's instructions
  skill.md              one source for the factory command
```

**Neutral event.** An adapter turns a hook call into this and turns the answer back into the tool's format:

| Field | Values |
|---|---|
| `kind` | `before_tool`, `after_question`, `user_command`, `stop`, `agent_stop` |
| `session`, `agent` | `agent` is empty for the main session |
| `action` | `shell`, `read`, `search`, `edit`, `connector`, `question`, `display`, `other` |
| `command`, `paths`, `inputs` | what the action works on; `edit` can name several files |

An action the adapter can't classify is refused for factory agents during a run. A guard that doesn't understand a call must not wave it through. This comes with step 4; until then `other` is allowed, as in 1.x.

**Role files.** The instructions stay as they are. The header becomes neutral, for example `effort: high`, `tier: strongest`, `access: report`, and each adapter maps it to models and permissions. The generated files say where they come from. This repo no longer holds a copy of them, so the two can't drift apart; `attach.sh` generates them in each project.

**Rules file.** Projects that use only Claude Code keep `CLAUDE.md`. With Codex, rules live in `AGENTS.md`, and `CLAUDE.md` imports it with `@AGENTS.md`, so nothing is kept twice.

**Approval.** Typing `approve` after the factory command works in both tools. Claude Code keeps the click as well. A click answers a question that names the version of the design; typed words count only for the version shown last.

### Codex needs care here

1. **Hooks must be trusted by the user** in `/hooks`, and again after each update. Until then they are skipped silently, so the factory would run unguarded. `start` must refuse unless a hook has reported in from this session.
2. **`finish` may not be able to commit.** The sandbox makes `.git` read-only. The user has to allow that one command; otherwise the work stays uncommitted and the report says so.
3. **Personalised tests need the network,** which the sandbox blocks by default. Same approach: ask for that one command, never for general access.
4. **One edit can touch many files.** `apply_patch` carries a patch as text, so ownership must be checked for every file in it, including moves and deletions.
5. **Agents' prompts may trigger the user-prompt hook too.** Anything with an `agent_id` must never count as the user choosing a mode or approving.
6. **Some tools bypass hooks,** such as hosted web search. The docs call hooks "a useful guardrail". Ours says the same, and the final checks don't depend on them.

## Which model does what

**Decision:** the agents that decide or judge use the strongest model included in the user's plan (2026-12-24). We don't save tokens there.

| Agents | Tier | Claude Code | Codex CLI |
|---|---|---|---|
| Orchestrator (design and plan), principal engineer, verifier, judge | `strongest` | `opus`, which always means the latest Opus | GPT-6.3 Astra where the plan offers it, otherwise GPT-6.2 Sol |
| Worker | `session` | the model of the user's session | the same |
| Memory, log checker | `light` | `sonnet` | GPT-6 Luna, to be tested |

- **"Included" matters.** Claude's Fable models are more capable than Opus, but on some plans they are billed as extra usage. The factory never picks one by itself; the user can set it in `profile.json`.
- **The engine can't see the user's plan.** Setup proposes these defaults, asks once where it depends on the plan, and saves the answer.
- **No silent downgrade.** The report names the model each agent really used, and points out when a `strongest` agent ran on something else.
- **Names are kept in one place** per adapter. Codex model names change, so they are checked again in step 4.
- **Shared blind spots:** the same model designs and judges. Fresh context helps, and frozen evals and the repo's own checks don't depend on a model at all.

Settings are kept per coding tool in `profile.json`, for example `"models": {"claude": {"worker": "sonnet"}}`, and changed with `factory.py models`. Claude Code names the model in its hooks from 2.1.345 on; for older versions it is read from the agent's transcript. The Codex side comes with step 4.

## Using fewer tokens

### Where they go today

Measured on the first real run: a small change, seven agents, no repairs. Cost is estimated with the usual price ratios (input 1, cache write 1.25, cache read 0.1, output 5). It is one run, so treat the numbers as a direction.

| Part | Share of cost |
|---|---|
| Your own session, conducting: 36 calls, each re-reading about 100,000 tokens | 43% |
| Orchestrator, both visits | 19% |
| Verifier | 12% |
| Principal engineer (asked for in this run) | 8% |
| Memory agent, which found nothing to learn | 7% |
| Judge | 6% |
| Worker, who wrote the code | 5% |

All output together was 27% of the cost. Of the text written, 52% was designs, plans and reports, 40% code and commands, and only 7% chat.

### What to do, biggest first

| Change | Rough saving | Risk to quality |
|---|---|---|
| **Fewer conductor calls.** The engine does the steps that need no judgement in one go (for example `task-done` followed by the next `wave`), and prints less. | 10-12% | None: the same gates run |
| **Skip the memory agent after a clean run.** The engine knows when nothing failed, was amended or was reported as a finding. | 7% on clean runs | Low |
| **Shorter reports.** Verdict first, no recap, no table of things that passed; details only for findings. | about 5% | Medium: evidence must stay |
| **Start runs in a new session,** not at the end of a long one. Advice in the docs. | Large when the session is long | None |
| **Compact JSON** in the files agents exchange | About 12% of those files, well under 1% of the cost | None |

### What is built, and what it saves

Checked against the first real run (1,082k tokens, counted as plain input). These are calculations on recorded calls, not new runs.

| Change | Saves on that run | State |
|---|---|---|
| Usage summary per run | nothing by itself | built; gives the same numbers as the analysis above |
| Next step comes along with an agent's answer; waves start by themselves | 6% (5 of 30 calls). Less than the 10-12% expected, because launching an agent and waiting for it still takes two calls. | built and confirmed live; falls back to asking if the hook doesn't fire |
| Don't read the engine's source | 36k tokens before the run, about 3% | built, an instruction only |
| No memory agent after a clean run | about 9%, with the calls around it | built; verifier and judge can report a lesson |
| Skills per agent | unknown | built, off by default |
| Simplified English (ASD-STE100 principles) | not measured; it is for clarity | built 2026-12-24, before the comparison runs, at the maintainer's request. Check in the next live runs that no evidence goes missing. |
| Shorter reports, compact JSON | about 5% expected | **waits for live runs**, because it changes what the judging agents write |

Together about 15-18% was expected on a clean run like that one. A run with repairs saves less.

**First live run of 2.0 (2026-12-24),** same project and request, both with a design review and no repairs: 705k tokens instead of 1,082k, 35% less.

| Where | Less, as a share of the first run | Because of 2.0? |
|---|---|---|
| Main session: 22 calls instead of 30 | 12% | Mostly. The hook came with all 6 agents that reported back, and the session never asked for the next step. |
| No memory agent | 7% | Yes |
| The other agents: fewer calls each | 16% | **Not shown.** None was blocked by mistake this time, but the request was also a little simpler (amounts with two decimals instead of exact ones), and runs vary. |

So about 19% can be put down to 2.0, close to the goal of 20%.

**Second live run (2026-12-24),** the same request in a worktree session: 627k tokens, passed without repairs. The mode, the approval and the guards worked there, and the hook came with all 6 agents again.

Three single runs show that this works, not how much it saves on average. The checks were as thorough as before: the verifier broke the code in 6 ways, and all were caught.

### Ponytail and caveman

Both are prompt files for coding agents. The numbers they advertise are their own.

| | [Ponytail] (MIT) | [Caveman] (Apache 2.0) |
|---|---|---|
| **What it does** | Makes the agent write the least code that fully works | Makes chat replies terse |
| **Fits** | The worker, inside the approved design | The conductor's chat |
| **Expected saving here** | Small directly, since the worker is 5% of the cost. Less code also means less to verify and judge. | About 2%. It tells the agent to write files such as reports in normal prose, and chat is 7% of the output. |
| **Keep it away from** | The orchestrator. The design is chosen on trade-offs, not on least code. | The design page, approval questions, evidence and learned rules |

**Decision:** both are optional and neither is built in (2026-12-24).

- **Opt in per agent** in `profile.json`, for example `"skills": {"worker": ["ponytail"]}`. The installer adds it to that agent's file. Setup mentions it only when the skill is already installed.
- **Not a dependency.** The factory installs nothing today, and these skills change on their own schedule. An update could change how agents behave in the middle of a project. Caveman's larger tools (input compression, its own command line) are out of scope.
- **Take the ideas that fit** into our own prompts, in our own words and with credit: answer first and no recap for reports; check every caller before a fix, and note the limit of a deliberate shortcut, for workers.

### Formats for the specs

| | Finding | Decision |
|---|---|---|
| **ASD-STE100** (simplified technical English) | Short active sentences and one term per thing make criteria and contracts harder to misread. It is about clarity first; shorter text is a bonus. | **Use its principles** in the prompts for requirements, design, plan and reports: at most 20 words in an instruction, active voice, one word for one thing, exact numbers. Not the full standard, which comes with its own approved dictionary. |
| **[TOON]** (compact replacement for JSON) | Measured on the trial's files: 12% smaller than what the agents wrote, the same as plain compact JSON. Designs and plans are about 85% sentences, and TOON only shrinks the structure around them. Its own docs advise against it for uneven data. | **Don't use it.** Compact JSON gives the same saving, and Python reads it without a new parser. |

### Tools that trim context

About 72% of the trial's cost was reading, so this is the right place to look. But these tools change what an agent sees, and our verifier and judge must see the real output.

| | [Headroom] (Apache 2.0) | [context-mode] (source-available, not open source) |
|---|---|---|
| **How it works** | A local proxy between the coding tool and the model that compresses what is sent. The original can be fetched back. | Its own tools run commands in a sandbox and return only the relevant part |
| **Claimed saving** | 21-57% of input in its four agent examples, but "little on prose", which is most of what our agents read | Up to 99% of a single large output |
| **Problem for us** | Every request passes through a third program. It may shorten the evidence the judge relies on. | Commands run through its tools bypass our shell guards. The factory refuses those tools during a run today, so with context-mode's hooks installed, agents could be sent to a tool they may not use. Needs Node 24. |

**Decision:** neither is built in. Fix the cause first: our own engine and prompts put too much into the context. Headroom works outside the factory, so anyone can try it; we test it with the method below and document the result. context-mode stays blocked during runs unless its commands can be checked by our guard.

[TOON]: https://github.com/toon-format/toon
[Headroom]: https://github.com/headroomlabs-ai/headroom
[context-mode]: https://github.com/mksglu/context-mode

**How we know it works:** the same three requests (small feature, bug fix, change across files), each run three times before and after each change. Keep a change only if the cost drops and the hidden evals, the verifier's findings and seeded bugs come out no worse. One change at a time.

[Ponytail]: https://github.com/DietrichGebert/ponytail
[Caveman]: https://github.com/JuliusBrussee/caveman

## Moving from 1.x

- `attach.sh /path` updates a 1.x project and keeps its settings, runs, flows and learned rules. `/factory` and all its options stay the same.
- `attach.sh --for codex /path` or `--for claude,codex` chooses the tools. The default is what the project already uses, or Claude Code.
- `state.json` gets a version number. A run started with 1.x must be finished or aborted first, as today.
- Agent files edited by hand would be overwritten. The installer names them and stops until the user agrees.

It is 2.0 because a second coding tool changes what gets installed and how a project chooses its tools. The new place for prompts already came with 1.1.0.

## Steps

Each is its own pull request into `feature/v2.0`, and `main` stays releasable throughout.

**On hold: everything that needs Codex** (0b, 4, the Codex part of 5, and 6), because nobody on the project has access yet. Steps 0a and 1 to 3 go ahead without it: the split is also useful for option B, should 0b fail. 2.0 is not released before it has run in Codex.

| # | Step | Done when |
|---|---|---|
| 0a | **Prove today's version.** One real run in Claude Code | Done 2026-12-24: passed without repairs. It exposed the worktree bug and wrong blocks, both fixed. |
| 0b | **Prove Codex can work.** A small throwaway probe | The six points above, and agent identity in `PreToolUse`, are answered with recorded hook data. If identity is missing, stop and revisit option B. |
| 1 | **Split without changing behaviour:** `guard.py`, `adapters/claude.py`, neutral events | Built: existing tests pass unchanged, a test keeps tool names out, and 84,097 recorded answers match. `CLAUDE.md` is still named until step 3. |
| 2 | **One source for roles and the skill,** Claude files generated from it | Built: all 8 files have the same instructions and settings as before, and Claude Code loads them |
| 3 | **Rules file setting and typed approval** | Built: tests cover both layouts, moving between them, and both ways to approve. Default installs are byte for byte the same. |
| 3a | **Model tiers** in the role files and `profile.json` | Built: tests cover a weaker and an unknown model. Reading the model works on all 7 agents of the first real run. |
| 3b | **Use fewer tokens:** a usage summary per run, then the changes above one by one, then optional skills | Partly built, and one live run done. Open: shorter reports, and the comparison on three requests, at least 20% cheaper on the three test requests, with no loss in quality |
| 4 | **Codex adapter** (also: the engine's own messages still say `/factory`) | The shared guard tests pass on recorded Codex data, plus tests for points 1 to 6 |
| 5 | **Installer and move from 1.x** (models chosen in agent files are already kept since 1.1.0) | Updating a real 1.x project loses nothing; running it twice changes nothing |
| 6 | **Trial and release** | A real run in each tool, in every mode; docs updated; `v2.0.0` tagged |

**Tests:** one shared set describes what every tool must block and allow. Each adapter runs it with hook data recorded from the real tool, so a third tool starts with a ready checklist.

## Risks

| Risk | What we do |
|---|---|
| Hook formats change between versions | Record the tested versions, keep sample data in the tests, refuse what can't be classified |
| Agent identity is optional in the Codex schema and undocumented | Step 0b settles it before the adapter is built |
| The prompts were tuned for Claude models | Judge by real runs in step 6; allow small per-tool additions, not copies |
| Saving tokens makes the checks weaker | Change one thing at a time, compare on the same requests, and never shorten evidence |
| The split breaks Claude Code users | Step 1 changes no behaviour and is merged first |

## After 2.0

GitHub Copilot CLI looks like the easiest third tool: its docs say hooks can block calls and are told which subagent is acting. Cursor and Gemini CLI would need option B.

## Decisions

**Made** (2026-12-24):

- Option A, for Claude Code and Codex CLI. Cursor and Gemini CLI are left out of 2.0.
- Ponytail and caveman are optional add-ons.
- The strongest model included in the plan for design, planning, review, verification and grading.
- ASD-STE100 principles for requirements, designs, plans and reports. Compact JSON instead of TOON.
- Headroom and context-mode are not built in.
- 1.0.0 is released, and the finished steps are released as 1.1.0 instead of waiting for Codex.

**Still needed:**

1. Who can run Codex CLI for steps 0b and 6? It needs a paid ChatGPT plan or an API key, or a volunteer who has one. Nothing here has been tried in Codex yet.

[hooks]: https://developers.openai.com/codex/hooks
[schema]: https://github.com/openai/codex/blob/main/codex-rs/hooks/schema/generated/pre-tool-use.command.input.schema.json
[subagents]: https://developers.openai.com/codex/subagents
[skills]: https://developers.openai.com/codex/skills
