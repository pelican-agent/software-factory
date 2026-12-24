# Software factory for Claude Code

Give it a request or a Jira ticket. It asks its questions, shows you the design to approve, then codes, verifies and grades on its own, and leaves the result **uncommitted** in your working tree for you to review. It can also only investigate, or commit and push, if you say so.

Attach it to any project with one command. Python standard library only.

> Early software. The engine and hooks are tested; the agent prompts have had little real-world use. Expect to tune them, and read the diff before you commit.

## Quick start

You need [Claude Code](https://code.claude.com/docs) (desktop or terminal), Python 3.9+ and git, on macOS or Linux.

```bash
git clone https://github.com/rrvrs/software-factory.git
software-factory/.factory/attach.sh "/path/to/your/repo"
```

Open that repo in Claude Code:

```
/factory setup                       once per repo: fit the checks and notes to it
/factory add a --json flag to export
/factory PROJ-123                    needs the Atlassian connector
/factory status | resume | abort
```

### Modes

| Type | Result |
|---|---|
| `/factory --read-only why is export slow` | Investigates, runs the checks and reports. The run fails if the code changed. |
| `/factory add a --json flag` | Verified changes, left uncommitted. The default. |
| `/factory --commit add a --json flag` | Verified changes, committed to a new `factory/...` branch |
| `/factory --push add a --json flag` | The same, and pushes that branch |

Add `--flows create-order` or `--flows all` to also run your [personalised tests](#personalised-tests), and `--logs` to check their logs.

Options go before the request. Type them each time; there is no setting to always push. `--commit` and `--push` need a clean working tree. Your own git hooks and signing apply. It never force-pushes, never pushes to an existing branch, and doesn't open pull requests, but prints the command.

## How it works

| Stage | Who | What |
|---|---|---|
| Requirements | your session | Reads the request, asks once, writes acceptance criteria |
| Design | orchestrator | Compares the realistic options and recommends one |
| Design review | principal engineer | Only for migrations, shared interfaces, security, new layers or close calls, or when you ask |
| **Approval** | **you** | Approve, change or stop, before any code is written |
| Plan and evals | orchestrator | Splits the work and writes the evals before any code exists |
| Code | up to 3 workers in parallel | Each edits only its own task's files and can't see the evals |
| Verify | verifier | Runs your checks, drives the program end to end, never edits code |
| Grade | judge | Every eval and every criterion, against your original words |
| Learn | memory | Turns mistakes into rules in `CLAUDE.md` |

A failed verdict opens a repair round, three at most. Then it stops and tells you what still fails.

## Personalised tests

`/factory setup` can turn your own API flows into tests: call the service, then check the rows in the database.

- **They run only when you ask,** with `--flows`, in plain words, or outside a run with `python3 .factory/factory.py flow run create-order`. `CLAUDE.md` lists them, so any later session knows they exist.
- **The engine runs them,** not an agent. Once asked for, they must pass on the final code before the run can finish.
- **Passwords stay in `~/.pgpass`.** `psql` reads them; the factory never shows or stores them. Hosts and users stay in `.factory/local.json`, which git ignores. API tokens are named by environment variable.
- **Database access is read-only,** one query at a time. Databases and services marked as production are refused. The API calls themselves can write, so point them at dev or staging.

**Logs, also only when you ask:** add `--logs` to look up each flow's request in Grafana, if that connector is available in your session. Having Grafana connected never triggers it. If it can't be reached, you decide whether to go on, and the report says "not verified". An agent does the lookup, so this is weaker proof than the API and database checks.

You need `psql`; other databases aren't supported yet. The format is in [.factory/README.md](.factory/README.md#personalised-tests).

## What is enforced by code

A small engine (`.factory/factory.py`) and Claude Code hooks hold the line, so these don't depend on an agent's word:

- No agent can commit, push, publish, deploy or write through a connector. Only the engine commits, after every gate has passed, and only if you typed `--commit` or `--push`.
- No plan, evals or code before you approve the design. A change to the design needs your approval again.
- Workers can't edit files their task doesn't own.
- Evals, criteria and checks are frozen before coding, and evals must fail first.
- A PASS is refused while a check or eval fails or a changed file belongs to no task, and counts only for the exact code it was given on.
- Checks that already fail stop the run until you decide.
- Personalised tests you didn't ask for can't run during a run.

**This is a guardrail, not a sandbox.** Shell commands are matched by pattern, so an unusual one can get through. Don't run it where the shell can reach production credentials.

Each run starts at least six agents, mostly on Opus by default, so it uses far more than a normal session. Change the `model` lines in `.claude/agents/factory-*.md` to spend less.

## What it adds to your repo

`.factory/`, `.claude/agents/factory-*.md`, `.claude/skills/factory/`, five hooks and a few allow rules in `.claude/settings.json`, and a section in `CLAUDE.md`. Existing settings and text are kept. [.factory/README.md](.factory/README.md) covers tuning, updating and removing it.

It detects JavaScript/TypeScript, Python, Java, Kotlin, Go, Rust, C#, Ruby, PHP, Elixir, Dart and Swift, and monorepos of them. For anything else, `/factory setup` helps you list the checks.

## Contributing

Run `tests/engine.sh`, `tests/no_git.sh` and `python3 -m unittest discover -s tests`; no dependencies or API key needed. A new guard needs a test for what it blocks and one for what it must still allow. If you change a prompt, say in the pull request what run made you change it.

## License

[Apache 2.0](LICENSE). An independent project, not affiliated with or endorsed by Anthropic.
