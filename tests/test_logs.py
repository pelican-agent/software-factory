# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Logs are looked up only when asked for, and an unavailable Grafana is never reported as a pass."""
import re
import unittest

from test_flows import FlowTest

CHECKER = "factory-log-checker"
LOGS = {"query": '{app="orders"} |= `{request_id}`', "expect": ["order created"], "reject": ["ERROR"]}


class LogTest(FlowTest):
    def build_with_logs(self, *options):
        self.flow(logs=LOGS)
        self.build("--flows", "create-order", "--logs", *options)
        self.verify_with_flows()

    def verify_with_flows(self):
        self.factory("run-flows")
        self.verify()

    def record(self, verdict, *lines, request_id=None):
        done = self.state()["flows"]["done"]
        request_id = request_id or done["results"][0]["request_id"]
        self.run_file("log-check/report.md", f"Code: {done['fingerprint']}\n")
        self.run_file("log-check/result.json", {"flows": [{"name": "create-order", "lines": [
            line.replace("ID", request_id) for line in lines]}]})
        return ["record", "logs", verdict]


class Asking(LogTest):
    def test_logs_are_not_checked_unless_asked(self):
        self.flow(logs=LOGS)
        self.build("--flows", "create-order")
        self.verify_with_flows()
        self.assertIn("factory-judge", self.factory("next"))
        self.refused(*self.record("PASS", "ID order created"), because="did not ask for a log check")

    def test_typed_option(self):
        self.flow(logs=LOGS)
        self.assertIn("log check was asked for", self.type_command("--flows create-order --logs fix it"))
        self.start()
        self.assertEqual(self.state()["logs"]["names"], ["create-order"])

    def test_nothing_to_check_is_refused_at_the_start(self):
        self.flow()
        self.refused("start", "x", "--logs", because="needs `--flows`")
        self.refused("start", "x", "--logs", "--flows", "all", because="None of create-order has it")

    def test_query_must_be_about_this_run(self):
        self.flow(logs={**LOGS, "query": '{app="orders"}'})
        self.refused("flow", "sync", because="{request_id}")


class Checking(LogTest):
    def test_pass_needs_the_right_lines(self):
        self.build_with_logs()
        self.assertIn(CHECKER, self.factory("next"))
        self.refused(*self.record("PASS"), because="no line carries the request id")
        self.refused(*self.record("PASS", "ID order created", request_id="factory-earlier-run"), because="no line carries")
        self.refused(*self.record("PASS", "ID started"), because="'order created' was not logged")
        self.refused(*self.record("PASS", "ID order created", "ID ERROR"), because="'ERROR' was logged")
        self.factory(*self.record("PASS", "ID order created"))
        self.judge()
        self.learn()
        self.assertIn("Logs of create-order: pass", self.factory("finish"))

    def test_failed_check_opens_a_repair(self):
        self.build_with_logs()
        self.factory(*self.record("FAIL"))
        self.assertIn("rework", self.factory("next"))
        self.assertIn("log-checker", self.factory("rework"))

    def test_running_the_flows_again_needs_a_new_check(self):
        self.build_with_logs()
        self.factory(*self.record("PASS", "ID order created"))
        self.assertIn("factory-judge", self.factory("next"))
        self.factory("run-flows")
        self.assertIn(CHECKER, self.factory("next"))

    def test_roles(self):
        self.build_with_logs()
        self.assertTrue(self.allowed("Write", agent=CHECKER, file_path=str(self.run_dir / "log-check/result.json")))
        self.assertFalse(self.allowed("Write", agent=CHECKER, file_path="src/app.txt"))
        self.assertTrue(self.allowed("mcp__grafana__query_loki_logs", agent=CHECKER, logql="{}"))
        self.assertFalse(self.allowed("mcp__grafana__update_dashboard", agent=CHECKER))
        self.assertFalse(self.allowed("Bash", command="python3 .factory/factory.py record logs PASS"))


class Unavailable(LogTest):
    def setUp(self):
        super().setUp()
        self.build_with_logs()
        self.factory(*self.record("UNAVAILABLE"))
        self.question = re.search(r'the question "([^"]+)"', self.factory("next")).group(1)

    def test_the_run_waits_for_the_user(self):
        self.answer_design("Try again", question=self.question)
        with self.assertRaisesRegex(AssertionError, "not settled"):
            self.judge()

    def test_going_on_is_reported_as_not_verified(self):
        self.answer_design("Go on without logs", question=self.question)
        self.judge()
        self.learn()
        self.assertIn("NOT VERIFIED", self.factory("finish"))

    def test_typed_choice(self):
        self.assertIn("go on without", self.type_command("skip-logs"))
        self.assertIn("factory-judge", self.factory("next"))


if __name__ == "__main__":
    unittest.main()
