# Contributing

Thanks for helping. For anything larger than a small fix, open an issue first so we can agree on the approach before you spend time on it.

Please don't report security problems in an issue. See [SECURITY.md](SECURITY.md).

## Set up

You need Python 3.11 or later and git. There is nothing to install, and no API key is needed to run the tests.

```bash
git clone https://github.com/<you>/software-factory.git
cd software-factory
python3 -m unittest discover -s tests
```

The database tests start a throwaway Postgres. They are skipped when no Postgres server is installed.

## Run the tests

All three must pass. CI runs them on Ubuntu and macOS.

```bash
tests/engine.sh
```

```bash
tests/no_git.sh
```

```bash
python3 -m unittest discover -s tests
```

To run one group while you work:

```bash
python3 tests/test_modes.py Shipping
```

## Where things are

| Path | What |
|---|---|
| `.factory/factory.py` | The engine: run state, gates, commit and push |
| `.factory/guard.py` | Who may do what during a run |
| `.factory/adapters/` | Everything specific to one coding tool. Nothing else may name it; a test checks that. |
| `.factory/rules.py` | The factory's section in `CLAUDE.md` or `AGENTS.md` |
| `.factory/paths.py` | Worktrees and file patterns |
| `.factory/flows.py` | Personalised API and database tests |
| `.factory/attach.sh` | Installs or updates the factory in a project |
| `.factory/roles/`, `.factory/skill.md` | What each agent and the factory command are told to do. Words that differ between coding tools stand in `{{braces}}`. |
| `plugin/`, `.claude-plugin/` | The Claude Code plugin: its launcher, hooks and manifests. `plugin/agents/` and `plugin/skills/` are generated; after a change to a prompt, run `python3 .factory/factory.py generate --plugin` and commit the result. |
| `.factory/writing.md` | The writing rules for requirements, designs, plans and reports. Prompts include them with `{{writing}}`. |
| `.factory/sources.py` | Reads those files; the adapter turns them into the tool's own |
| `tests/` | `support.py` plays the agents' part in a run |

## What a good change looks like

- **A guard needs two tests:** one for what it blocks and one for what it must still allow.
- **A bug fix needs a test** that fails without it.
- **A prompt change needs a reason.** Say in the pull request which run made you change it.
- **Standard library only,** and it must work on Python 3.11. `check_python.py` also has to run on older ones.
- **Keep it simple.** Clear names, small functions. Docstrings say what the code doesn't.
- **Update the docs** and add a line under "Unreleased" at the top of [CHANGELOG.md](CHANGELOG.md), adding that heading if it is missing, when users will notice the change.

## Pull requests

1. Fork the repo and branch from `main`.
2. Keep each pull request to one topic.
3. Fill in the template, including what you did not test.

[@rrvrs](https://github.com/rrvrs) reviews every change and is the only one who merges.

By contributing you agree that your work is licensed under [Apache 2.0](LICENSE), and to follow the [code of conduct](CODE_OF_CONDUCT.md).
