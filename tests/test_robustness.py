# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""A run can't pass by changing its own rules, and damage to it stays inside it."""
import json
import subprocess
import time
import unittest

from support import FactoryTest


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

    def test_connector_sql(self):
        self.assertFalse(self.allowed("mcp__pg__query", sql="DELETE FROM users"))
        self.assertFalse(self.allowed("mcp__pg__query", sql="with x as (update users set a=1 returning *) select * from x"))
        self.assertTrue(self.allowed("mcp__pg__query", sql="select updated_at, deleted from users"))
        self.assertTrue(self.allowed("mcp__jira__search", query="create a report and update the docs"))


if __name__ == "__main__":
    unittest.main()
