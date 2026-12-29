# Software factory

In a Claude Code session on this folder:

    /factory setup                 once per repo: fit the checks and notes to it
    /factory PROJ-123
    /factory --read-only | --commit | --push <request>     default: leave changes uncommitted
    /factory --flows create-order <request>                also run these personalised tests
    /factory --flows create-order --logs <request>         and look up their logs in Grafana
    /factory add a --json flag to the export command
    /factory approve               approve the design you were shown by typing instead of clicking
    /factory status | resume | abort

It asks its questions and shows you the design to approve, then runs alone and leaves the result uncommitted in the working tree, unless you typed `--commit` or `--push`.

| Stage | Who | Output in `.factory/runs/<id>/` |
|---|---|---|
| Requirements | main session | `requirements.md` |
| Design | `factory-orchestrator` | `design.json`, `design.md` (the page you approve), `design-details.md` |
| Design review, when it matters | `factory-principal-engineer` | `design-review/report.md`, `fixes.json`; earlier versions in `reviews/` |
| Approval | you | recorded by a hook |
| Tasks and evals | `factory-orchestrator` | `plan.json`, `evals.json`, `evals/` |
| Code | `factory-worker`, up to 3 at once | the working tree |
| Checks and end-to-end | `factory-verifier` | `verifier/report.md` |
| Logs, only if you asked | `factory-log-checker` | `log-check/` |
| Grade | `factory-judge` | `judge/report.md`, `judge/grades.json` |
| Lessons | `factory-memory` | rules in `CLAUDE.md` |

Use `--flows create-order,refund` or `--flows=create-order,refund` to select multiple flows. Each name must be present. An empty `--flows=` stops the request.

Before `plan-ok` runs the first eval, it checks every entry in `evals.json`. A command needs a nonblank `run` string. If you set `timeout`, use a positive, finite number of seconds. Use an integer for `expect_exit` (default `0`). A rubric needs a nonblank `question` string.

If the design lists `ai_decisions`, each one with a real model needs a command eval with `"real_model": true` and `"cases": {"catch": 10, "ordinary": 10}` or more. It exits with `3` when the model doesn't answer; the run then waits for you. `run-evals --without-model` goes on without it, and the report says that the decision is untested.

A failed verdict opens a repair round, three at most. After that the run stops and reports what still fails. Wrong sentences in Markdown, reStructuredText or AsciiDoc files need none: the verifier or the judge puts the right ones in `text-fixes.json`, and the engine corrects them and runs the checks and evals again.

`factory.py` and the hooks in `.claude/settings.json` enforce the rest: agents can't commit, push, publish or write through connectors (the main session may post to a progress channel you named); workers edit only their task's files and can't read the evals; nothing is planned or built before you approve the design; evals, criteria and checks are frozen before coding, and evals must fail first; a PASS counts only for the exact code it was given on. Shell commands are matched by pattern, so treat this as a guardrail, not a sandbox. The engine also stops if HEAD or any branch or tag moved.

- **Tune it:** `.factory/profile.json` holds the checks, convention files, notes for the agents, files to ignore, worker count, repair rounds `max_criteria`, above which a request is built in slices (30), and `progress_tools`, the tools of one channel that the main session may post progress to (none). Agent prompts are in `.factory/roles/` and the command's in `.factory/skill.md`. The writing rules they share are in `.factory/writing.md`; they follow the principles of ASD-STE100, simplified technical English, without its dictionary. After an edit, run `python3 .factory/factory.py generate`, which writes the files Claude Code loads. An update replaces all of them.
- **Models:** `python3 .factory/factory.py models` shows the model of each agent. `models strongest=claude-opus-5-5`, `models worker=sonnet` or `models judge=fable` changes a tier or one agent; `models worker=` goes back to the default. An agent's own setting beats its tier's. They are kept in `profile.json` under `models`, separately for each coding tool. Fable can be billed as extra usage on some plans.
- **Tokens:** `python3 .factory/factory.py usage [run id]` shows calls, tokens and share of cost for your session and each agent.
- **Extra skills for an agent:** if you have installed a skill such as [ponytail](https://github.com/DietrichGebert/ponytail), an agent can start with it: `"skills": {"claude": {"worker": ["ponytail"]}}` in `profile.json`, then `python3 .factory/factory.py generate`. None is used by default, and the factory installs none. Keep style skills away from the agents that design and judge.
- **Learned rules:** `python3 .factory/factory.py rules-file AGENTS.md` (or `CLAUDE.md`) moves them, with the list of personalised tests, and updates the agents. The setting is `rules_file` in `profile.json`. Commit the change before the next run.
- **Plugin:** the engine then sits with the plugin and works on the repo your session is in. In the menu its command shows as `/factory:factory`; plain `/factory` works too, and means the repo's own copy where there is one. Every command on this page that starts with `python3 .factory/factory.py` is one you can ask Claude to run after `/factory`. Models are limited to `opus`, `sonnet`, `haiku` and `fable`, and extra skills need an attached copy. `.factory/.gitignore` keeps the folder private; it says how to share the checks and tests with your team. Setup keeps the settings in the repo's main folder, and a new worktree takes them from there.
- **Another repo:** `.factory/attach.sh "/path/to/repo"`, then `/factory setup` there. Several paths work; so does running it again to update.
- **No git:** the factory keeps a private baseline in `.factory/snapshot.git`. `python3 .factory/factory.py diff` shows the change either way.
- **Worktrees:** a run belongs to the worktree it was started in, and its result stays there. A new worktree has these files only if you commit them.
- **"The hooks did not see this command":** the guards aren't active, so nothing may start. If a plain `start` command is refused too, trust the folder, then open a new session in it.
- **Damaged run:** `python3 .factory/factory.py abort --force --reason "..."` closes it and leaves the code alone.
- **Remove it:** delete `.factory`, `.claude/agents/factory-*`, `.claude/skills/factory`, and the hook entries that call `.factory/factory.py` in `.claude/settings.json`.

## Personalised tests

One file per flow in `.factory/flows/`, meant to be committed:

```json
{
  "name": "create-order",
  "description": "POST /orders, then check the new row",
  "writes": true,
  "start": "npm run dev",
  "ready": "/health",
  "base_url": "http://localhost:3000",
  "headers": {"Authorization": "Bearer ${ORDERS_TOKEN}"},
  "steps": [
    {"http": "POST /orders", "body": {"sku": "A1"}, "expect": 201,
     "expect_body": {"$.status": "NEW"}, "save": {"id": "$.id"}},
    {"db": "orders-dev", "sql": "select status from orders where id = :id::int",
     "expect": [["NEW"]], "retry_seconds": 10}
  ]
}
```

| Field | Meaning |
|---|---|
| `writes` | Whether running it changes data. A read-only run accepts only flows where this is `false`. |
| `start`, `ready` | The command that runs the service from this code, and a path that answers once it is up (`ready_seconds`, default 60). The engine stops it afterwards. |
| `base_url` | Without `start`, a service that is already running. That doesn't prove your change works, and the report says so. A host other than this machine needs `"environment": "dev"` or `"staging"`. |
| `${NAME}` | An environment variable, in headers and bodies. Its value is hidden in output. |
| `save`, `{id}`, `:id` | Keep a value from the response; use it as `{id}` in later calls and `:id` in SQL. Cast it if the column isn't text. |
| `expect` | The status code of a call, or all rows of a query, in order. `null`, numbers and `true` work. |
| `retry_seconds` | Ask again until the rows match, for services that write after they answer. |
| `request_id_header` | Each run sends a unique id in `X-Request-Id`, or in the header you name here. |

Databases are named here and described in `.factory/local.json`, which git ignores, so each developer has their own:

```json
{"databases": {"orders-dev": {"host": "db.dev.example.com", "port": 5432, "database": "orders", "user": "reader", "environment": "dev"}}}
```

The password comes from the matching line in `~/.pgpass`, which must be `chmod 600`. Queries run in a read-only transaction; a database user with read-only rights is still the safer choice.

For log checks with `--logs`, add what to look for. The service has to write the request id to its log:

```json
"logs": {"query": "{app=\"orders\"} |= `{request_id}`", "expect": ["order created"], "reject": ["ERROR"]}
```

    python3 .factory/factory.py flow list | databases | sync
    python3 .factory/factory.py flow run create-order

`sync` checks the files and updates the list in `CLAUDE.md`. Run it after editing a flow.
