# Changelog

Changes that users will notice. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). There are no numbered releases yet.

## Unreleased

### Added

- The report and `python3 .factory/factory.py usage` show the tokens each agent used.
- An agent can start with a skill you have installed, set under `skills` in `profile.json`.
- Choose the model per agent or tier with `python3 .factory/factory.py models`. The report names the model each agent really ran on and points out when it isn't the chosen one.
- Learned rules can live in `AGENTS.md`: `python3 .factory/factory.py rules-file AGENTS.md`.
- Design approval: the factory compares options, and nothing is built until you approve the design. A principal engineer agent reviews risky ones first.
- Modes: `--read-only`, `--commit` and `--push`. The default still leaves changes uncommitted.
- Personalised API and database tests with `--flows`, and Grafana log checks with `--logs`. Both run only when you ask.
- `abort --force` closes a run whose own files are damaged.
- Contributing guide, security policy, code of conduct, and issue and pull request templates.

### Changed

- Runs use fewer tokens: the next step comes along with each agent's answer, and the memory agent runs only when something went wrong or an agent reports a lesson.
- Typing `/factory approve` counts only for the version of the design you were shown last, and only on its own: `approve, but ...` approves nothing.
- Agent and command prompts now live in `.factory/roles/` and `.factory/skill.md`. The files in `.claude/` are generated from them with `python3 .factory/factory.py generate`.
- Workers follow explicit standards for simplicity, naming and docstrings.
- Acceptance criteria and checks are frozen during a run, together with the evals.
- A report counts only for the code it names.
- Existing projects need `attach.sh` run again to get the new hooks and agents.

### Fixed

- Attaching to a project that has an `AGENTS.md` but no `CLAUDE.md` no longer makes Claude Code stop reading the `AGENTS.md`.
- The desktop app's progress list works during a run.
- Agents are no longer blocked for writing a report that mentions a blocked command, for using a copy of a factory file, or for `git archive`.
- In the desktop app, a run in a worktree session ignored `--commit` and `--push`, couldn't record your design approval, and ran without its guards. Hooks now find the run in whichever worktree it is.
- `start` and `resume` refuse to run when the hooks aren't active, for example in a folder that isn't trusted.
- A file changed outside every task no longer slips through a pass.
- A damaged run no longer blocks other sessions in the same repo.
- Commands started by a check or eval no longer keep running afterwards.

### Security

- The guard for the factory's own files now looks at what a command writes to. It also catches deleting the whole folder, paths held in variables, and tools such as `perl -pi`, `ln` and `dd`.
- Agents can't read stored database credentials, run database clients directly, or change data through a connector's SQL.

## 2026-12-24

- Initial release.
