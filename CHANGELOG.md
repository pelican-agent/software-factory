# Changelog

Changes that users will notice. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [1.3.2] - 2026-12-29

Finish or abort an active run before you update.

### Added

- What an AI model decides in your product is tried with a real model. A run could pass although the AI check it built raised a false alarm in 9 of 10 ordinary cases, because its tests used a scripted model that always gives the right answer. The design now lists every such decision with how it is tested, and the plan is refused without an eval that asks the real model about at least 10 cases it must catch and 10 ordinary ones. A free model on your machine comes first, and a paid one is used only if you allow it. If no real model was tried, the page you approve and the first lines of the report say so.
- If that model doesn't answer, the run asks you to start it. You can also go on without it; the report then says that the decision is untested.

### Changed

- A wrong sentence in a document no longer costs a repair round. The verifier or the judge writes the right one, the engine puts it in, and the checks and evals run once more. The report lists every sentence changed this way. In one run, three repair rounds failed only on such sentences.
- The page you approve shows a change that was made in another way than the principal engineer asked in one line of at most 25 words. The full text is in the details file. Before, two such changes made a page of 500 words three times as long.
- Scheduling the hourly restart job is part of the first step after you approve, and again when a run moves to another session. Before, a session could forget it until a usage limit had already stopped the run.
- A corrected eval runs three times, also one from an earlier slice. The others run once.

### Fixed

- Workers may copy or search the repo with `.factory` left out, for example with `rsync --exclude .factory`. This was refused.
- `start` works when the command holds the engine's path in a variable. It was refused with the advice to trust the folder. The rule that each step belongs to one agent now covers such commands too.

## [1.3.1] - 2026-12-29

Finish or abort an active run before you update.

### Changed

- The main session runs the checks and the evals as soon as the code is built, before the verifier starts. Each new eval runs three times, so one that depends on chance shows up at once. Failing checks open a repair round without a verifier. The verifier and the judge read the results with `factory.py results` and don't wait for slow commands.
- A verifier can pass the code only if it explains every eval that fails.
- A Mac doesn't go to sleep on its own while checks or evals run.
- A plan needs at least one eval for every two criteria, and a task that covers more than 10 criteria needs a reason. `plan-ok` prints how many tasks run at the same time.
- The main session schedules an hourly job in its own session, where Claude Code offers that, so a run goes on after a usage limit has reset. Agents that a limit stopped are continued, not started again.
- Workers give every client in a test an address on this machine, so that no test reaches a real service. The verifier looks for tests that could.

### Fixed

- A faulty eval can no longer fail a run whose code is right. The verifier or the judge proves the fault, the orchestrator corrects the eval on the record, and only the evals and the judge run again. This uses no repair round. `factory.py eval-changes` shows what a correction changed.
- The memory agent saves its rules in small edits. Before, it put everything in one script, which a permission check could refuse, and all lessons were lost.
- Commands are no longer refused for a word they only search for, such as `grep 'psql'` or `grep "git push"`. Workers may list the run folder, but still can't read the evals. `git remote -v` and keeping the Mac awake work during a run.
- When a run moves to a new session, you are told to archive the earlier one, and that one stops reporting on the run.

## [1.3.0] - 2026-12-26

Finish or abort an active run before you update.

### Added

- Large requests are built in slices. Above 30 acceptance criteria (`max_criteria` in `profile.json`), the design has to cut the request into slices or say why you want it in one piece. You approve the design once. Each slice is then planned, built, verified and graded before the next one starts, and the evals of earlier slices keep running. You can stop after any slice with what works: `finish --stop-here`.
- `factory.py diff --slice` shows only what changed since the last finished slice, so the verifier doesn't read the earlier ones again.
- You approve one short page: what gets built, why, how it could fail and what would show it first, when another option would be better, what you accept, what only you can decide, the slices, and the result of the review. The design is refused if this page has more than 500 words. Interfaces, files, risks, tests and the compared options are in `design-details.md` in the run folder.
- A design has to argue against itself. Every option says how it would most likely fail, every rejected one says what would make it the better choice, and a design that names no way for its recommendation to fail is refused. The principal engineer makes the case for the strongest other option before judging the recommended one.
- The page you approve says what the run used so far and who used it. After each slice you see the total and the cost of that slice.
- When the main session already holds more than 150,000 tokens, you hear that a new session is cheaper: before a run starts, after the baseline checks, on the page you approve and after each slice. A run goes on in a new session with `/factory resume`.
- You can name one channel for progress in `progress_tools` in `profile.json`, for example a chat thread. Only the main session may post there, and all other connectors stay read-only during a run.

### Changed

- The design review comes to an end. The principal engineer can pass a design with changes: they decide each solution, the orchestrator puts it in the design, and the plan is refused until every change has an eval. If a solution turns out to be wrong, the orchestrator corrects it on the record: the principal engineer checks the correction if a review is left, and you see both versions with the reason. A design fails only if another option should be built or a criterion can't be met. A second review looks only at what changed, and after two reviews you decide. You can still ask for another one.
- A run keeps every reviewed version of the design with its report, in `reviews/` in the run folder. `factory.py design-changes` shows what changed since the last one.
- The design page says when the version you see has not been reviewed, and lists changes that were asked for but left out.

### Fixed

- Token totals and shares use current prices. Reading cached tokens again was counted at twice its price on Opus 5.6, and an hour-long cache at less than its price. One large run was shown about 14% too high.
- Agents may use `psql` and the other Postgres clients on a throwaway server of their own, through its socket in a new temporary folder. Other databases stay off limits, also on a local port, which can be a tunnel.
- Writing a Python script or another program that only mentions a database client is no longer refused.
- Asking for another review of a version that was already reviewed did nothing.

## [1.2.0] - 2026-12-24

### Added

- The factory is a Claude Code plugin: install it once and type `/factory` in any repo. `attach.sh` still works, and a repo's own copy goes before the plugin. Settings are kept in the repo's main folder, so they outlive the worktree where you ran setup.

### Changed

- The factory needs Python 3.11 or later, because 3.9 and 3.10 no longer get security fixes. If `python3` is older, it looks for a newer one by itself. If there is none, the installer stops before it changes your project.
- The repository moved to `pelican-agent/software-factory`. GitHub redirects the old links and git addresses.
- Requirements, designs, plans and reports follow writing rules based on ASD-STE100, simplified technical English: short active sentences, one word for one thing, exact numbers. They are in `.factory/writing.md`.

### Fixed

- `plan-ok` now reports invalid eval fields before running any commands. Previously, a malformed `run` value could crash the engine after earlier evals had already run.
- `design-ok` reports malformed `review_triggers` without a traceback.
- An empty `--flows=` no longer takes the first word of the request as a flow name. The command also rejects empty names between commas.
- Flow validation reports malformed IPv6 hosts and invalid port numbers in `base_url`.
- Flows close HTTP error responses even when the connection drops while reading the body.
- Agents can no longer change `.factory/writing.md` with a shell command during a run.

## [1.1.0] - 2026-12-24

To update a project, run `attach.sh` on it again. Finish or abort any active run first.

### Added

- Learned rules can live in `AGENTS.md`: `python3 .factory/factory.py rules-file AGENTS.md`.
- Choose the model per agent or tier with `python3 .factory/factory.py models`. The report names the model each agent really ran on and points out when it isn't the chosen one. Models you had chosen by editing the agent files are kept.
- The report and `python3 .factory/factory.py usage` show the tokens each agent used.
- An agent can start with a skill you have installed, set under `skills` in `profile.json`.

### Changed

- Runs use fewer tokens: the next step comes along with each agent's answer, and the memory agent runs only when something went wrong or an agent reports a lesson. This adds a sixth hook, which runs on every message and can't block one.
- Agent and command prompts now live in `.factory/roles/` and `.factory/skill.md`. The files in `.claude/` are generated from them with `python3 .factory/factory.py generate`, so edit the sources. As before, an update replaces edited prompts.
- Typing `/factory approve` counts only for the version of the design you were shown last, and only on its own: `approve, but ...` approves nothing.

### Fixed

- Attaching to a project that has an `AGENTS.md` but no `CLAUDE.md` no longer makes Claude Code stop reading the `AGENTS.md`. If that happened to a project with 1.0.0, run `python3 .factory/factory.py rules-file AGENTS.md` there.

## [1.0.0] - 2026-12-24

The first numbered release. Everything below came after the initial commit.

### Added

- Design approval: the factory compares options, and nothing is built until you approve the design. A principal engineer agent reviews risky ones first.
- Modes: `--read-only`, `--commit` and `--push`. The default still leaves changes uncommitted.
- Personalised API and database tests with `--flows`, and Grafana log checks with `--logs`. Both run only when you ask.
- `abort --force` closes a run whose own files are damaged.
- Contributing guide, security policy, code of conduct, and issue and pull request templates.

### Changed

- Workers follow explicit standards for simplicity, naming and docstrings.
- Acceptance criteria and checks are frozen during a run, together with the evals.
- A report counts only for the code it names.
- Existing projects need `attach.sh` run again to get the new hooks and agents.

### Fixed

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

[1.3.1]: https://github.com/pelican-agent/software-factory/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/pelican-agent/software-factory/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/pelican-agent/software-factory/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/pelican-agent/software-factory/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/pelican-agent/software-factory/releases/tag/v1.0.0
