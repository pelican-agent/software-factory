# Software Factory

![From request to verified code: a factory line with five stations, which are design, you approve, build, verify and grade.](docs/social-preview.png)

[![CI](https://github.com/pelican-agent/software-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/pelican-agent/software-factory/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache_2.0-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)

Turn a request or a Jira ticket into reviewed, tested code. A team of AI agents designs, builds, verifies and grades the change. You approve the design before any code is written, and a small engine enforces the rules, so a pass doesn't rest on an agent's word.

It runs in [Claude Code](https://code.claude.com/docs) today. Version 2.0 is planned to add other coding agents, starting with Codex CLI.

> [!WARNING]
> **Early software.** The engine and hooks are well tested, but the agents have finished only a handful of runs in real use, one of them large. Read the diff before you ship it.

## Contents

[About](#about) · [Features](#features) · [Example](#example) · [Requirements](#requirements) · [Install](#install) · [Usage](#usage) · [How it works](#how-it-works) · [Personalised tests](#personalised-tests) · [Safety](#safety) · [Configuration](#configuration) · [Updating and removing](#updating-and-removing) · [Contributing](#contributing)

## About

When one agent plans a change, writes it and tests it, a wrong assumption can survive all three steps. Software Factory gives those jobs to separate agents, each starting with a fresh context. The one that writes the code doesn't see the evals that grade it, and the ones that check it judge the result against your original words.

You answer its questions once and approve the design. From there it runs on its own: it plans the work, writes the evals, builds, verifies, grades and repairs, and hands you a report. It is for developers who use Claude Code and want changes they can trust. For a typo, a normal session is enough.

## Features

- **You approve the design.** The factory compares realistic options and recommends one. Nothing is built until you agree.
- **Tests come first.** Evals are written and frozen before the code, refused if they already pass, and hidden from the agents that write the code.
- **You decide how far it goes.** Investigate only, leave changes uncommitted, commit to a new branch, or push it.
- **Specs that are hard to misread.** Requirements, designs, plans and reports follow the principles of ASD-STE100, simplified technical English.
- **Your own API and database tests,** with optional log checks in Grafana, run only when you ask.
- **Your own skills.** If you use one such as [ponytail](https://github.com/DietrichGebert/ponytail) or [caveman](https://github.com/JuliusBrussee/caveman), an agent can start with it. This needs an attached copy. [How to set it](.factory/README.md).
- **It learns.** Mistakes become short rules in your `CLAUDE.md` or `AGENTS.md`.
- **Nothing to install** beyond Python's standard library.

## Example

A real run on a small sample project, from `/factory --commit add a --json option to the list command`:

| | |
|---|---|
| **Design** | Two options compared, the simpler one recommended, reviewed by the principal engineer and approved by the user |
| **Code** | 3 files, 79 lines added, 59 of them tests |
| **Verifier** | Broke the new code in 10 ways to see if the tests notice (they did, every time), and compared 96 runs of the old and new program |
| **Evals** | 7 of the 8 scripted ones failed before the work; the other guards existing behaviour. All 8 passed after, and the judge passed the ninth, on the README. |
| **Result** | Passed without repairs in under 7 minutes, committed to a new branch |
| **Cost** | 6 agents, about 627,000 tokens counted as plain input |

## Requirements

- macOS or Linux
- [Claude Code](https://code.claude.com/docs), desktop or terminal
- Python 3.11 or later, and git. If `python3` is older, as on many Macs, the factory uses a newer one when it finds it.
- Optional: the Atlassian connector for Jira tickets, `psql` for database tests, a Grafana connector for log checks

Each run starts at least five agents, mostly on Opus, so it uses far more than a normal session. The report shows what each one used.

## Install

Install the plugin once, inside Claude Code, and use it in every repo:

```text
/plugin marketplace add pelican-agent/software-factory
/plugin install factory@software-factory
```

Then type `/factory` with your request in any repo. The first run finds your checks by itself. `/factory setup` is optional and fits the factory to a repo.

The plugin adds nothing to a repo except a `.factory/` folder that git ignores. When there are any, learned rules and the list of your personalised tests go into `CLAUDE.md`.

<details>
<summary>Or attach a copy to one repo</summary>

Choose this when a team wants the same version for everyone, checked in with the code.

```bash
git clone https://github.com/pelican-agent/software-factory.git
software-factory/.factory/attach.sh "/path/to/your/repo"
```

Open the repo in a new Claude Code session and run `/factory setup` once. Where a repo has its own copy, that copy is used and the plugin stays out of the way.

It adds:

- `.factory/`: the engine, your settings and the run folders
- `.claude/agents/factory-*.md` and `.claude/skills/factory/`: the agents and the `/factory` command
- `.claude/settings.json`: six hooks and a few allow rules
- `CLAUDE.md`: a section for engineering rules. If your project has only an `AGENTS.md`, the section goes there and `CLAUDE.md` imports it.

Your existing settings and text are kept.

</details>

Setup finds the commands that lint, test and build your repo, runs them once and shows you the result. It detects JavaScript, TypeScript, Python, Java, Kotlin, Go, Rust, C#, Ruby, PHP, Elixir, Dart and Swift, and monorepos of them. For anything else it helps you list the commands.

## Usage

```text
/factory add a --json flag to export
/factory PROJ-123
/factory --read-only why is the export slow
```

It asks its questions once, shows you the design to approve, then works alone and reports back.

| Command | Result |
|---|---|
| `/factory <request>` | Verified changes, left **uncommitted** for you to review |
| `/factory --read-only <request>` | A report. The run fails if the code changed. |
| `/factory --commit <request>` | Verified changes, committed to a new `factory/...` branch |
| `/factory --push <request>` | The same, and pushes that branch |
| `/factory status`, `resume`, `abort` | Show, continue or stop a run |

Add `--flows <names>` to run your [personalised tests](#personalised-tests), and `--logs` to check their logs.

- Options go before the request. Type them each time; there is no setting to always push.
- `--commit` and `--push` need a clean working tree. Your own git hooks and signing apply.
- It never force-pushes, never pushes to an existing branch, and doesn't open pull requests.

## How it works

```mermaid
flowchart LR
    A[Requirements] --> B[Design]
    B --> C{You approve}
    C -->|change it| B
    C -->|approve| D[Plan and evals]
    D --> E[Code]
    E --> F[Verify]
    F --> G[Grade]
    G --> H[Learn and report]
    F -->|fails| D
    G -->|fails| D
```

| Stage | Who | What |
|---|---|---|
| Requirements | your session | Reads the request, asks once, writes acceptance criteria |
| Design | orchestrator | Compares the realistic options, looks for the way each one fails, recommends one and sums it up on one page for you |
| Design review | principal engineer | Only for risky or close decisions, or when you ask. Decides the technical trade-offs and writes down each change, which then gets its own test |
| **Approval** | **you** | Approve, change or stop, by clicking or by typing `/factory approve` |
| Plan and evals | orchestrator | Splits the work and writes the evals |
| Code | up to 3 workers at once | Each edits only its own task's files |
| Checks and evals | your session | Runs them as soon as the code is built, so no agent waits for them |
| Verify | verifier | Drives the program end to end and explains every eval that fails; never edits code, but corrects wrong sentences in documents |
| Grade | judge | Checks every eval and criterion against your original words |
| Learn | memory | Turns mistakes into rules. Skipped when nothing went wrong. |

A failed verdict opens a repair round, three at most. Then it stops and tells you what still fails.

If your product relies on what an AI model decides, a scripted model in the tests proves little. The design names each such decision, and an eval asks a real model about cases it must catch and ordinary ones: a free model on your machine if there is one, a paid one only if you allow it. If none was tried, the report says so first.

A request with more than 30 acceptance criteria is built in slices. You approve the design once; then each slice is planned, built, verified and graded before the next one starts, with up to three repair rounds of its own. You can stop after any slice and keep what works.

## Personalised tests

Setup can turn your own API flows into tests: call the service, then check the rows in the database.

- **Only when you ask,** with `--flows`, in plain words, or outside a run:

  ```bash
  python3 .factory/factory.py flow run create-order
  ```

- **Passwords stay in `~/.pgpass`.** The factory never shows or stores them. Hosts and users stay in a file that git ignores.
- **Database access is read-only,** and production is refused. The API calls themselves can write, so point them at dev or staging.
- **Logs are a separate request.** `--logs` looks them up in Grafana. If it can't be reached, the report says "not verified".

Only Postgres is supported so far. See the [file format](.factory/README.md#personalised-tests).

## Safety

The engine and hooks enforce these, whatever an agent says:

- No agent can commit, push, publish, deploy or write through a connector. The one exception: the main session may post to a progress channel that you name. Only the engine commits, after every check has passed, and only if you typed `--commit` or `--push`.
- No plan, evals or code before you approve the design. Changing the design needs your approval again.
- No build while a change the principal engineer asked for has no eval, unless the design you approved drops it and says why. A change that was corrected is shown with both versions.
- Workers can't edit files outside their task.
- Criteria, checks and evals can't change once the work has started, except to correct a wrong eval, which the report shows you.
- A pass is refused while a check or eval fails, and counts only for the exact code it was given on.

> [!IMPORTANT]
> **This is a guardrail, not a sandbox.** Shell commands are matched by pattern, so an unusual one can get through. Don't run it where the shell can reach production credentials.

Found a way around a guard? Please report it privately, as described in [SECURITY.md](SECURITY.md).

## Configuration

`.factory/profile.json` holds your checks, conventions, notes for the agents, ignored files, number of workers, repair rounds, the number of criteria above which a request is built in slices, and one channel for progress messages if you want one.

The agents that design, verify and grade run on `opus`, which is always the latest Opus. Workers use your session's model, and the rest use `sonnet`. To see or change that, ask in a session where the factory is installed, or with an attached copy run:

```bash
python3 .factory/factory.py models
python3 .factory/factory.py models worker=sonnet
```

The report names the model each agent really ran on, and points out when it isn't the one you chose. A weaker model for the agents that judge the work makes the checks weaker too.

**To spend less,** start a run in a new session. Your session reads its whole conversation again at every step, so a long one makes the run expensive. `python3 .factory/factory.py usage` shows where the tokens of the last run went.

To keep learned rules in `AGENTS.md`, where other coding tools read them too, run `python3 .factory/factory.py rules-file AGENTS.md`. It moves them and makes `CLAUDE.md` import that file.

The [reference](.factory/README.md) covers every setting, folders without git, worktrees and damaged runs.

## Updating and removing

**Plugin:** `/plugin` updates or removes it, for all your repos at once. Finish active runs first. What it kept for a repo is in that repo's `.factory` folder.

**Attached copy:** to update, pull this repo and run `attach.sh` on your project again. Your settings, runs and learned rules are kept, but edits to the agent files are overwritten. Finish or abort any active run first.

To remove it, delete `.factory`, `.claude/agents/factory-*` and `.claude/skills/factory`, then the hook entries that call `.factory/factory.py` in `.claude/settings.json`.

## Contributing

Bug reports, ideas and pull requests are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md), and please follow the [code of conduct](CODE_OF_CONDUCT.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

Use [issues](https://github.com/pelican-agent/software-factory/issues) for questions too. [@rrvrs](https://github.com/rrvrs) maintains the project and reviews every change.

## License

[Apache 2.0](LICENSE). An independent project, not affiliated with or endorsed by Anthropic.
