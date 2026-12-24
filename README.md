# Software Factory

[![CI](https://github.com/rrvrs/software-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/rrvrs/software-factory/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache_2.0-blue.svg)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)

Turn a request or a Jira ticket into reviewed, tested code. A team of AI agents designs, builds, verifies and grades the change. You approve the design before any code is written, and a small engine enforces the rules, so a pass doesn't rest on an agent's word.

It runs in [Claude Code](https://code.claude.com/docs) today. Version 2.0 is planned to add other coding agents, starting with Codex CLI.

> [!WARNING]
> **Early software.** The engine and hooks are well tested, but the agents have only done a few small runs in real use, none of which needed repairs or several workers at once. Read the diff before you ship it.

## Contents

[Features](#features) · [Requirements](#requirements) · [Install](#install) · [Usage](#usage) · [How it works](#how-it-works) · [Personalised tests](#personalised-tests) · [Safety](#safety) · [Configuration](#configuration) · [Updating and removing](#updating-and-removing) · [Contributing](#contributing)

## Features

- **You approve the design.** The factory compares realistic options and recommends one. Nothing is built until you agree.
- **Tests come first.** Evals are written and frozen before the code, must fail at first, and stay hidden from the agents that write the code.
- **You decide how far it goes.** Investigate only, leave changes uncommitted, commit to a new branch, or push it.
- **Your own API and database tests,** run only when you ask.
- **It learns.** Mistakes become short rules in your `CLAUDE.md` or `AGENTS.md`.
- **Nothing to install** beyond Python's standard library.

## Requirements

- macOS or Linux
- [Claude Code](https://code.claude.com/docs), desktop or terminal
- Python 3.9 or later, and git
- Optional: the Atlassian connector for Jira tickets, `psql` for database tests, a Grafana connector for log checks

Each run starts at least five agents, mostly on Opus, so it uses far more than a normal session. The report shows what each one used.

## Install

```bash
git clone https://github.com/rrvrs/software-factory.git
software-factory/.factory/attach.sh "/path/to/your/repo"
```

Open your repo in Claude Code and fit the factory to it, once:

```text
/factory setup
```

Setup finds the commands that lint, test and build your repo, runs them once and shows you the result. It detects JavaScript, TypeScript, Python, Java, Kotlin, Go, Rust, C#, Ruby, PHP, Elixir, Dart and Swift, and monorepos of them. For anything else it helps you list the commands.

<details>
<summary>What it adds to your repo</summary>

- `.factory/`: the engine, your settings and the run folders
- `.claude/agents/factory-*.md` and `.claude/skills/factory/`: the agents and the `/factory` command
- `.claude/settings.json`: six hooks and a few allow rules
- `CLAUDE.md`: a section for engineering rules. If your project has only an `AGENTS.md`, the section goes there and `CLAUDE.md` imports it.

Your existing settings and text are kept.

</details>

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
| Design | orchestrator | Compares the realistic options and recommends one |
| Design review | principal engineer | Only for risky or close decisions, or when you ask |
| **Approval** | **you** | Approve, change or stop, by clicking or by typing `/factory approve` |
| Plan and evals | orchestrator | Splits the work and writes the evals |
| Code | up to 3 workers at once | Each edits only its own task's files |
| Verify | verifier | Runs your checks and drives the program end to end; never edits code |
| Grade | judge | Checks every eval and criterion against your original words |
| Learn | memory | Turns mistakes into rules. Skipped when nothing went wrong. |

A failed verdict opens a repair round, three at most. Then it stops and tells you what still fails.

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

- No agent can commit, push, publish, deploy or write through a connector. Only the engine commits, after every check has passed, and only if you typed `--commit` or `--push`.
- No plan, evals or code before you approve the design. Changing the design needs your approval again.
- Workers can't edit files outside their task.
- Criteria, checks and evals can't change once the work has started, except to correct a wrong eval, which the report shows you.
- A pass is refused while a check or eval fails, and counts only for the exact code it was given on.

> [!IMPORTANT]
> **This is a guardrail, not a sandbox.** Shell commands are matched by pattern, so an unusual one can get through. Don't run it where the shell can reach production credentials.

Found a way around a guard? Please report it privately, as described in [SECURITY.md](SECURITY.md).

## Configuration

`.factory/profile.json` holds your checks, conventions, notes for the agents, ignored files, number of workers and repair rounds. 

The agents that design, verify and grade run on `opus`, which is always the latest Opus. Workers use your session's model, and the rest use `sonnet`. To see or change that:

```bash
python3 .factory/factory.py models
python3 .factory/factory.py models worker=sonnet
```

The report names the model each agent really ran on, and points out when it isn't the one you chose. A weaker model for the agents that judge the work makes the checks weaker too.

**To spend less,** start a run in a new session. Your session reads its whole conversation again at every step, so a long one makes the run expensive. `python3 .factory/factory.py usage` shows where the tokens of the last run went.

To keep learned rules in `AGENTS.md`, where other coding tools read them too, run `python3 .factory/factory.py rules-file AGENTS.md`. It moves them and makes `CLAUDE.md` import that file.

The [reference](.factory/README.md) covers every setting, folders without git, worktrees and damaged runs.

## Updating and removing

To update, pull this repo and run `attach.sh` on your project again. Your settings, runs and learned rules are kept, but edits to the agent files are overwritten. Finish or abort any active run first.

To remove it, delete `.factory`, `.claude/agents/factory-*` and `.claude/skills/factory`, then the hook entries that call `.factory/factory.py` in `.claude/settings.json`.

## Contributing

Bug reports, ideas and pull requests are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md), and please follow the [code of conduct](CODE_OF_CONDUCT.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

Use [issues](https://github.com/rrvrs/software-factory/issues) for questions too. [@rrvrs](https://github.com/rrvrs) maintains the project and reviews every change.

## License

[Apache 2.0](LICENSE). An independent project, not affiliated with or endorsed by Anthropic.
