# Software factory

In a Claude Code session on this folder:

    /factory setup                 once per repo: fit the checks and notes to it
    /factory PROJ-123
    /factory --read-only | --commit | --push <request>     default: leave changes uncommitted
    /factory add a --json flag to the export command
    /factory approve               approve the design by typing instead of clicking
    /factory status | resume | abort

It asks its questions and shows you the design to approve, then runs alone and leaves the result uncommitted in the working tree, unless you typed `--commit` or `--push`.

| Stage | Who | Output in `.factory/runs/<id>/` |
|---|---|---|
| Requirements | main session | `requirements.md` |
| Design | `factory-orchestrator` | `design.json`, `design.md` |
| Design review, when it matters | `factory-principal-engineer` | `design-review/report.md` |
| Approval | you | recorded by a hook |
| Tasks and evals | `factory-orchestrator` | `plan.json`, `evals.json`, `evals/` |
| Code | `factory-worker`, up to 3 at once | the working tree |
| Checks and end-to-end | `factory-verifier` | `verifier/report.md` |
| Grade | `factory-judge` | `judge/report.md`, `judge/grades.json` |
| Lessons | `factory-memory` | rules in `CLAUDE.md` |

A failed verdict opens a repair round, three at most. After that the run stops and reports what still fails.

`factory.py` and the hooks in `.claude/settings.json` enforce the rest: agents can't commit, push, publish or write through connectors; workers edit only their task's files and can't read the evals; nothing is planned or built before you approve the design; evals, criteria and checks are frozen before coding, and evals must fail first; a PASS counts only for the exact code it was given on. Shell commands are matched by pattern, so treat this as a guardrail, not a sandbox. The engine also stops if HEAD or any branch or tag moved.

- **Tune it:** `.factory/profile.json` holds the checks, convention files, notes for the agents, files to ignore, worker count and repair rounds. Agent prompts are in `.claude/agents/factory-*.md`.
- **Another repo:** `.factory/attach.sh "/path/to/repo"`, then `/factory setup` there. Several paths work; so does running it again to update.
- **No git:** the factory keeps a private baseline in `.factory/snapshot.git`. `python3 .factory/factory.py diff` shows the change either way.
- **Worktrees:** a new worktree has these files only if you commit them.
- **Damaged run:** `python3 .factory/factory.py abort --force --reason "..."` closes it and leaves the code alone.
- **Remove it:** delete `.factory`, `.claude/agents/factory-*`, `.claude/skills/factory`, and the hook entries that call `.factory/factory.py` in `.claude/settings.json`.
