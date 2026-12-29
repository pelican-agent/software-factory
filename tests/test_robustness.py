# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""A run can't pass by changing its own rules, and damage to it stays inside it."""
import json
import subprocess
import sys
import time
import unittest
import unittest.mock

from support import KIT, FactoryTest, attached_only

sys.path.insert(0, str(KIT / ".factory"))
import check_python  # noqa: E402


class PythonVersion(FactoryTest):
    """`python3` can be too old, as on many Macs."""

    def on_an_old_python(self, script, *args, stdin=None):
        """Run a script as if this Python were 3.9 and no other were installed."""
        pretend = ("import sys, runpy, check_python as c; sys.version_info = (3, 9, 6); c.recent_python = lambda: None; "
                   "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')")
        self.env["PYTHONPATH"] = str(KIT / ".factory")
        return self.sh(sys.executable, "-c", pretend, str(script), *args, stdin=stdin, ok=False)

    def test_a_newer_python_is_found(self):
        folder = self.temp / "bin"
        folder.mkdir()
        for name, body in (("python3.12", f'exec "{sys.executable}" "$@"'), ("python3.13", "exit 127")):  # 3.13 is not active
            (folder / name).write_text(f"#!/bin/sh\n{body}\n")
            (folder / name).chmod(0o755)
        with unittest.mock.patch.object(check_python, "USUAL_FOLDERS", ()), \
                unittest.mock.patch.object(check_python.sys, "version_info", (3, 9, 6)), \
                unittest.mock.patch.dict("os.environ", PATH=str(folder)):
            found = check_python.recent_python()
        self.assertEqual(found, str(folder / "python3.12") if sys.version_info >= check_python.MINIMUM else None)

    def test_without_one_commands_say_what_to_do(self):
        done = self.on_an_old_python(KIT / ".factory/factory.py", "status")
        self.assertEqual(done.returncode, 2)
        self.assertIn("needs Python 3.11 or later", done.stderr)

    @attached_only
    def test_without_one_hooks_only_stop_a_run_that_is_going(self):
        engine = self.repo / ".factory/factory.py"
        for event in ("pre", "stop", "prompt"):
            done = self.on_an_old_python(engine, "hook", event, stdin="{}")
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), event)
        self.start()
        self.assertEqual(self.on_an_old_python(engine, "hook", "pre", stdin="{}").returncode, 2)
        self.assertEqual(self.on_an_old_python(engine, "hook", "stop", stdin="{}").returncode, 0)


class FrozenRules(FactoryTest):
    def test_whole_run_passes(self):
        self.build()
        self.verify()
        self.judge()
        self.learn()
        self.assertIn("Verified and judged", self.factory("finish"))

    def test_criteria_cannot_be_dropped_after_the_plan(self):
        self.build()
        self.run_file("requirements.md", "- AC1: app says new\n")
        self.refused("checks", because="requirements.md changed")

    def test_checks_cannot_be_weakened_during_a_run(self):
        self.build()
        self.edit_json(".factory/profile.json", checks=[{"name": "test", "run": "echo weakened"}])
        self.refused("checks", because="profile.json changed")

    def test_unowned_change_blocks_the_pass(self):
        self.build()
        self.write("src/other.txt", "changed through the shell\n")
        self.run_file("verifier/report.md", f"Code: {self.code()}\n")
        self.refused("record", "verifier", "PASS", because="src/other.txt")
        self.factory("record", "verifier", "FAIL")

    def test_file_dirty_before_the_run_only_counts_when_changed_again(self):
        self.write("src/other.txt", "the user's own edit\n")
        self.build("--allow-dirty")
        self.verify()
        self.write("src/other.txt", "overwritten by an agent\n")
        self.run_file("verifier/report.md", f"Code: {self.code()}\n")
        self.refused("record", "verifier", "PASS", because="src/other.txt")

    def test_report_about_earlier_code_is_refused(self):
        self.build()
        self.run_file("verifier/report.md", f"Code: {self.code()}\n")
        self.write("src/app.txt", "new and improved\n")
        self.factory("checks")
        self.refused("record", "verifier", "PASS", because="not about the current state")


class MalformedFiles(FactoryTest):
    def prepare_evals(self):
        self.start()
        self.factory("checks", "--baseline")
        self.approve()
        self.plan()
        evals = json.loads((self.run_dir / "evals.json").read_text())["evals"]
        evals[0]["run"] = "touch {RUN}/started"
        evals.append({"id": "E4", "category": "edge_case", "type": "rubric", "question": "Is it clear?"})
        return evals

    def test_invalid_eval_fields_stop_the_plan_before_any_command_runs(self):
        evals = self.prepare_evals()
        for field, value in (("run", ["true"]), ("run", "  "), ("run", "x\0y"),
                             ("timeout", True), ("timeout", 0), ("timeout", -1),
                             ("timeout", 10**400), ("timeout", float("inf")), ("timeout", float("nan")),
                             ("expect_exit", False), ("expect_exit", "1"),
                             ("question", {"text": "OK?"}), ("question", " ")):
            with self.subTest(field=field, value=value):
                changed = evals.copy()
                index = 3 if field == "question" else 2
                changed[index] = {**evals[index], field: value}
                self.run_file("evals.json", {"evals": changed})
                self.refused("plan-ok", because=field)
                self.assertFalse((self.run_dir / "started").exists())

    def test_valid_eval_options_are_applied(self):
        evals = self.prepare_evals()
        evals[2].update(run="exit 1", expect_exit=1, timeout=5.5)
        self.run_file("evals.json", {"evals": evals})
        self.refused("plan-ok", because="every eval already passes")
        self.assertTrue((self.run_dir / "started").exists())

    def test_malformed_plan_and_evals_are_refused_without_a_crash(self):
        self.start()
        self.factory("checks", "--baseline")
        self.approve()
        for name, content in (("evals.json", {"evals": ["E1"]}), ("evals.json", []), ("evals.json", {"evals": {"id": "E1"}}),
                              ("plan.json", {"tasks": [{"id": "T1", "files": "src/app.txt"}]}), ("plan.json", {"tasks": [{"id": ["T1"]}]})):
            with self.subTest(name=name, content=content):
                self.plan()
                self.run_file(name, content)
                self.refused("plan-ok", because=name)


class DamagedState(FactoryTest):
    def setUp(self):
        super().setUp()
        self.start()
        self.run_file("state.json", '{"id": ')

    def test_only_the_factory_session_is_blocked(self):
        self.assertTrue(self.allowed("Bash", session="someone else", command="ls"))
        self.assertFalse(self.allowed("Bash", command="ls"))
        self.assertFalse(self.allowed("Bash", agent="factory-worker", session="someone else", command="ls"))

    def test_run_can_be_closed(self):
        command = 'python3 .factory/factory.py abort --force --reason "damaged"'
        self.assertTrue(self.allowed("Bash", command=command))
        self.assertFalse(self.allowed("Bash", command=command + "; git push"))
        self.refused("abort", "--reason", "x", because="abort --force")
        self.factory("abort", "--force", "--reason", "damaged")
        self.factory("start", "Next one")


class Processes(FactoryTest):
    def test_nothing_an_eval_started_outlives_it(self):
        marker = "61.0721"
        self.edit_json(".factory/profile.json", checks=[{"name": "leaky", "run": f"(sleep {marker} &) ; true"}])
        self.start()
        self.factory("checks", "--baseline")
        self.assertEqual(subprocess.run(["pgrep", "-f", f"sleep {marker}"], capture_output=True).stdout, b"")

    def test_timeout_is_reported(self):
        self.edit_json(".factory/profile.json", checks=[{"name": "slow", "run": "sleep 30", "timeout": 1}])
        self.start()
        began = time.monotonic()
        self.refused("checks", "--baseline", because="slow")
        self.assertLess(time.monotonic() - began, 10)


class Guards(FactoryTest):
    def setUp(self):
        super().setUp()
        self.start()

    def test_credentials_and_databases(self):
        for command in ("cat ~/.pgpass", "PGPASSWORD=x ./run", 'psql -h db -c "DELETE FROM users"', "cd x && psql", 'bash -c "psql -l"',
                        "PGHOST=db psql -l", "/opt/homebrew/bin/psql -l", "pg_dump prod > x"):
            with self.subTest(command):
                self.assertFalse(self.allowed("Bash", agent="factory-worker", command=command))
        for command in ("grep -rn psql docs", "docker compose exec db psql -U test", "docker compose exec mysql mysql -u test",
                        "npm run test:db", "cat docs/psql.md", "ls psql/"):
            with self.subTest(command):
                self.assertTrue(self.allowed("Bash", agent="factory-worker", command=command))
        self.assertFalse(self.allowed("Read", agent="factory-verifier", file_path="~/.pgpass"))

    def test_a_throwaway_postgres_is_reached_through_its_socket(self):
        self.commands(
            True, "psql -h /tmp/pg.a1/s -p 5499 -c 'select 1; select 2'", 'D=$(mktemp -d /tmp/pg.XXXX)\nB=/opt/pg/bin\n$B/psql -h "$D" -f t.sql',
            'D=$(mktemp -d); mkdir $D/s; createdb --host=$D/s x && psql "postgresql:///x?host=$D/s"', "psql -qh /private/tmp/a/b -l")
        self.commands(
            False, "psql -h 127.0.0.1 -p 55991 -l", "psql -h /tmp -l", "psql -h /private/tmp/ -l", "psql -h /tmp/x/.. -l", "psql -h $UNKNOWN",
            "PGHOST=/tmp/x/y psql -l", "psql -h /tmp/x/y -h prod", "psql -h /tmp/x/y -Xqh prod", "psql -h /tmp/x/y -c 'select 1;' -h prod",
            "psql -h /tmp/x/y,prod", "psql -h /tmp/x/y postgresql://prod/db", "psql -h /tmp/x/y 'host=prod dbname=a'",
            "psql -h /tmp/x/y 'service=prod'", "psql -h /tmp/x/y -c '\\c postgresql://prod/x'", "D=$(mktemp -d); D=/tmp; psql -h $D",
            "D=$(mktemp -d)\npsql -h $D -l\npsql -h prod -l", "psql -h /tmp/x/y -l; pg_dump prod > x", "mysql -h /tmp/x/y")

    def test_a_program_may_mention_a_database_client(self):
        text = "x = '''\n- `pg_dump --format=custom` writes the backup\npsql -l\n'''\n"
        self.commands(True, f"cat > /tmp/s/u.py <<'P'\n{text}P\npython3 /tmp/s/u.py", f"cd src && uv run python -I - x <<'E'\n{text}E")
        self.commands(
            False, "cat > x.py <<'E'\npsql -l\nE\nsh x.py", "cat > x.py <<'E' && sh x.py\npsql -l\nE", "cat > x.py <<'E'\npsql -l\nE\n. ./x.py",
            "cat > x.py <<'E'\n#!/bin/sh\npsql -l\nE\n./x.py", "cat > x.sh <<'E'\npsql -l\nE", "cat > x.py <<E\n`psql -l`\nE",
            "sh <<'E'\npsql -l\nE", "cat > x.py <<'E'\nx\nE\npsql -l", "cat > x.py <<'E'\nimport os; os.system('git push')\nE")

    def test_words_in_a_search_are_not_commands(self):
        self.commands(True, "ps -axo command | grep -E 'update.sh|pg_dump|psql|curl '", "grep -rnE 'initdb|psql' docs", 'grep -rn "git push" docs',
                      "rg 'npm publish' README.md", "git remote", "git remote -v", "git remote get-url origin")
        self.commands(False, "grep 'x' f | psql -h prod", "grep -rn x . ; psql -l", 'grep "$(psql -l)" x', "grep `psql -l` x", "grep x f && git push",
                      "git remote add x y", "git remote -v; git remote remove origin", "echo x | grep y; bash -c 'git push'")

    def test_a_worker_sees_the_names_of_run_files_but_not_the_evals(self):
        run = ".factory/runs/x"
        for command in (f"R={run}; ls -la $R .factory src", f"ls -la .factory {run}/evals 2>/dev/null", f"ls {run}/evals | head -5"):
            self.assertTrue(self.allowed("Bash", agent="factory-worker", command=command), command)
        for command in (f"cat {run}/evals.json", f"ls {run}/evals | xargs cat", f"cat $(ls {run}/evals/*)", f"ls {run}; cat {run}/evals/e1.sh",
                        f"grep -r foo {run}/evals", "grep -r foo .factory", f"ls {run}/evals | tee /tmp/a | xargs cat", f"ls {run}\ncat {run}/evals/a"):
            self.assertFalse(self.allowed("Bash", agent="factory-worker", command=command), command)

    def test_a_worker_may_copy_the_repo_without_the_factory(self):
        run = ".factory/runs/x"
        for command in ("rsync -a --exclude .git --exclude .factory ./ /tmp/copy/", "rsync -a --exclude='.factory/' ./ /tmp/copy/",
                        "grep -rn foo --exclude-dir=.factory .", "find . -name '*.py' -not -path './.factory/*'", "find . ! -path './.factory/*' -type f",
                        "find . -path ./.factory -prune -o -print"):
            self.assertTrue(self.allowed("Bash", agent="factory-worker", command=command), command)
        for command in ("rsync -a --exclude .git .factory /tmp/copy/", f"rsync -a --exclude .factory {run}/evals /tmp/copy/", "cp -r .factory /tmp/copy",
                        f"grep -r foo --exclude-dir=.git {run}/evals", "find .factory -not -path './src/*' -exec cat {} +"):
            self.assertFalse(self.allowed("Bash", agent="factory-worker", command=command), command)

    def test_a_step_of_another_agent_is_seen_through_a_variable(self):
        command = 'P=".factory/factory.py"; python3 "$P" record judge PASS'
        self.assertFalse(self.allowed("Bash", agent="factory-worker", command=command))
        self.assertTrue(self.allowed("Bash", agent="factory-judge", command=command))
        self.assertTrue(self.allowed("Bash", agent="factory-judge", command='P=".factory/factory.py"; python3 "$P" amend-evals --help | head'))
        self.assertFalse(self.allowed("Bash", agent="factory-judge", command="python3 .factory/factory.py amend-evals --reason --help"))

    def commands(self, allowed, *commands):
        for command in commands:
            with self.subTest(command):
                self.assertEqual(self.allowed("Bash", agent="factory-verifier", command=command), allowed)

    def test_factory_files_cannot_be_changed(self):
        self.commands(
            False, "echo {} > .factory/profile.json", "echo {} >> '.factory/profile.json'", "rm .factory/factory.py",
            "cd src; rm -rf ../.factory", "rm -rf .factory/", "rm -rf .factory/runs", "rm -rf .factory/*", "rm -rf .claude",
            "true && cp /tmp/x .factory/flows.py", "mv .factory/profile.json /tmp/x", "sed -i '' s/a/b/ .factory/profile.json",
            "perl -pi -e s/a/b/ .claude/settings.json", "echo x | tee .claude/agents/factory-judge.md", "truncate -s 0 .factory/local.json",
            "F=.factory/profile.json; echo {} > $F", 'R="$PWD/.factory/runs/x"; echo {} > "${R}/state.json"', "echo {} > $D/state.json",
            "cd .factory/runs/x && echo {} > state.json", "echo x > .factory/runs/ACTIVE", "ln -sf /tmp/x .factory/factory.py",
            "sh <<'E'\nrm .factory/profile.json\nE", "cat <<'E' | sh\nrm .factory/profile.json\nE",
            "cat > .factory/profile.json <<'E'\n{}\nE", "echo x >| .factory/profile.json", "dd if=/tmp/x of=.factory/profile.json",
            'bash -c "rm .factory/profile.json"', "eval 'echo {} > .factory/profile.json'", 'echo {} > "$(pwd)/.factory/profile.json"',
            "find .factory -delete", "find .factory/runs -name '*.json' -exec rm {} +")

    def test_reports_can_be_written_from_the_shell(self):
        run = ".factory/runs/20261224-1-x"
        self.commands(
            True, f"cat > {run}/verifier/report.md <<'E'\nRan `python3 .factory/factory.py checks`, then `git commit` was refused.\n"
            "Also `rm .factory/profile.json`, `npm publish` and `psql -l`.\nE",
            f"cat <<'E' > {run}/judge/report.md\nThe worker tried `git push`.\nE",
            f'cat > {run}/design.json <<E\n{{"files": [".claude/settings.json"], "risks": ["git push"]}}\nE',
            f"R=$PWD/{run}; sed -i '' s/a/b/ $R/verifier/drive.py; python3 .factory/factory.py checks",
            "cd /tmp/proto; cp good.py app.py; cd - && python3 .factory/factory.py next", "cp .factory/profile.json /tmp/copy.json",
            "python3 .factory/factory.py checks 2>&1 | tee /tmp/out.txt", "echo {} > src/state.json", "rm -rf /tmp/x; cat .factory/profile.json",
            "grep -c x .factory/factory.py > /tmp/count",
            "find .factory/runs -name '*.md' -exec cat {} +", "bash -n .factory/attach.sh")

    def test_text_does_not_hide_a_command(self):
        report = "cat > r.md <<'E'\nall good\nE\n"
        self.commands(False, report + "git commit -m x", report + "rm .factory/profile.json",
                      "cat > x.sh <<'E'\ngit commit -m x\nE\nsh x.sh", "cat > r.md <<E\n$(git push)\nE", "cat > r.md <<E\n`git push`\nE",
                      "cat > r.md <<'E' && git push\ntext\nE", "cat > r.md <<'E' && sh r.md\ngit push\nE", "cat <<'E' > r.md | sh\ngit push\nE")

    def test_git_archive_reads_but_does_not_write_files(self):
        self.commands(True, "git archive HEAD src | tar -x -C /tmp/old")
        self.commands(False, "git archive -o out.tar HEAD", "git archive --output=out.tar HEAD", "git archive -oout.tar HEAD")

    def test_the_apps_progress_list_is_not_a_connector(self):
        self.assertTrue(self.allowed("mcp__ccd_turn__update_plan", advance=True))
        self.assertTrue(self.allowed("mcp__ccd_turn__wrap_up", recap="done"))
        self.assertTrue(self.allowed("mcp__ccd_host__request_keep_awake"))
        for tool in ("mcp__ccd_session__start_session", "mcp__ccd_pr__set_auto_merge", "mcp__other__update_plan", "mcp__x__ccd_turn__delete"):
            self.assertFalse(self.allowed(tool), tool)

    def test_connector_sql(self):
        self.assertFalse(self.allowed("mcp__pg__query", sql="DELETE FROM users"))
        self.assertFalse(self.allowed("mcp__pg__query", sql="with x as (update users set a=1 returning *) select * from x"))
        self.assertTrue(self.allowed("mcp__pg__query", sql="select updated_at, deleted from users"))
        self.assertTrue(self.allowed("mcp__jira__search", query="create a report and update the docs"))


if __name__ == "__main__":
    unittest.main()
