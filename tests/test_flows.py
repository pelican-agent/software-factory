# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Personalised tests run only when asked, against the current code, and never change a database themselves."""
import http.client
import io
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from postgres import PASSWORD, Postgres, server_programs
from support import KIT, SESSION, FactoryTest, attached_only

sys.path.insert(0, str(KIT / ".factory"))
import flows  # noqa: E402

SERVICE = '''
import json, os, socketserver, subprocess, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
STATUS = open("src/app.txt").read().strip()
orders = {}
class Service(BaseHTTPRequestHandler):
    def reply(self, status, body, **headers):
        self.send_response(status)
        for name, value in headers.items(): self.send_header(name, value)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())
    def do_GET(self):
        if self.path == "/moved": return self.reply(302, {}, Location="http://example.test/")
        if self.path == "/health": return self.reply(200, {})
        order = orders.get(self.path.rpartition("/")[2])
        self.reply(200 if order else 404, order or {})
    def do_POST(self):
        order = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("Authorization") != "Bearer s3cret-token": return self.reply(401, {"you sent": self.headers.get("Authorization")})
        order.update(id=str(len(orders) + 1), status=STATUS, seen=self.headers["X-Request-Id"])
        orders[order["id"]] = order
        if os.environ.get("ORDERS_SQL"):
            subprocess.Popen(["sh", "-c", "sleep 1; " + os.environ["ORDERS_SQL"]], env={**os.environ, "SKU": order["sku"], "STATUS": STATUS})
        self.reply(201, {"order": order})
    def log_message(self, *args): pass
class LocalServer(HTTPServer):
    def server_bind(self):  # HTTPServer's own looks up the host name, which can take minutes on hosted Macs
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address
LocalServer(("127.0.0.1", int(sys.argv[1])), Service).serve_forever()
'''


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class FlowTest(FactoryTest):
    def setUp(self):
        super().setUp()
        self.env.update(ORDERS_TOKEN="s3cret-token", PYTHONUNBUFFERED="1")
        self.port = free_port()
        self.write("src/service.py", SERVICE)
        self.git("add", "-A", "src")
        self.git("commit", "-qm", "service")

    def flow(self, name="create-order", **changes):
        flow = {"name": name, "description": "Create an order and read it back", "writes": True,
                "start": f"exec python3 src/service.py {self.port}", "ready": "/health", "base_url": f"http://127.0.0.1:{self.port}",
                "headers": {"Authorization": "Bearer ${ORDERS_TOKEN}"},
                "steps": [{"http": "POST /orders", "body": {"sku": "A1"}, "expect": 201, "save": {"id": "$.order.id"},
                           "expect_body": {"$.order.status": "new", "$.order.seen": "{request_id}"}},
                          {"http": "GET /orders/{id}", "expect": 200}], **changes}
        self.write(f".factory/flows/{name}.json", flow)
        return flow

    def database(self, port, environment="dev"):
        self.write(".factory/local.json", {"databases": {"orders-dev": {
            "host": "127.0.0.1", "port": port, "database": "postgres", "user": "app", "environment": environment}}})


class Asking(FlowTest):
    def test_never_run_unless_asked(self):
        self.flow()
        self.build()
        self.refused("run-flows", because="did not ask")
        self.assertNotIn("personalised", self.factory("next"))
        self.assertIn("Available, not requested: create-order", self.finish())

    def test_requested_flow_must_pass_on_the_final_code(self):
        self.flow()
        self.type_command("--flows create-order make it say new")
        self.build()
        self.run_file("verifier/report.md", f"Code: {self.code()}\n")
        self.factory("run-evals")
        self.assertIn("create-order", self.factory("next"))
        self.refused("record", "verifier", "PASS", because="asked for personalised tests")
        self.assertIn("PASS  create-order", self.factory("run-flows"))
        self.factory("record", "verifier", "PASS")
        self.write("src/app.txt", "new, broken\n")
        self.run_file("verifier/report.md", f"Code: {self.code()}\n")
        self.refused("record", "verifier", "PASS", because="on the current code first")
        self.assertIn('expected "new", got "new, broken"', self.factory("run-flows"))
        self.refused("record", "verifier", "PASS", because="personalised tests fail: create-order")

    def test_requested_flow_is_in_the_report(self):
        self.flow()
        self.build("--flows", "all")
        self.factory("run-flows")
        self.assertIn("- create-order: pass", self.finish())

    def test_typed_forms(self):
        for typed, names in (("--flows a,b fix it", ["a", "b"]), ("--flows=a fix it", ["a"]), ("PROJ-1 --push --flows a", ["a"])):
            self.type_command(typed)
            request = json.loads((self.repo / f".factory/runs/requests/{SESSION}.json").read_text())
            self.assertEqual(request["flows"], names)
        for typed in ("--flows --push fix it", "--flows= fix it", "--flows a,,b fix it", "PROJ-1 --flows=,"):
            with self.subTest(typed=typed):
                self.assertIn("--flows needs names", self.type_command(typed))

    def test_bad_requests_are_refused_at_the_start(self):
        self.flow()
        self.refused("start", "x", "--flows", "nope", because="Available: create-order")
        self.refused("start", "x", "--flows", "all", "--mode", "read-only", because="changes data")
        self.flow("check-db", steps=[{"db": "orders-dev", "sql": "select 1", "expect": [["1"]]}])
        self.refused("start", "x", "--flows", "check-db", because="not in .factory/local.json")
        self.database(1, environment="prod")
        self.refused("start", "x", "--flows", "check-db", because="marked prod")

    def test_broken_flow_nobody_asked_for_does_not_stop_a_run(self):
        self.write(".factory/flows/broken.json", "{")
        self.assertIn("CLAUDE.md was not updated", self.start())

    def test_flow_cannot_change_during_the_run(self):
        self.flow()
        self.build("--flows", "all")
        self.flow(steps=[{"http": "GET /health", "expect": 200}])
        self.refused("run-flows", because="flow or .factory/local.json changed")
        self.assertFalse(self.allowed("Bash", command="echo {} > .factory/flows/create-order.json"))
        self.assertFalse(self.allowed("Bash", agent="factory-worker", command="python3 .factory/factory.py run-flows"))
        self.refused("flow", "run", "create-order", because="a factory run is active")

    def test_read_only_run_reports_a_failing_flow(self):
        self.flow("read-order", writes=False, steps=[{"http": "GET /orders/7", "expect": 200}])
        self.start("--mode", "read-only", "--flows", "read-order")
        self.factory("checks", "--baseline")
        code = self.state()["baseline_checks"]["fingerprint"]
        self.run_file("verifier/report.md", f"Code: {code}\n")
        self.refused("record", "verifier", "PASS", because="asked for personalised tests")
        self.factory("run-flows")
        self.factory("record", "verifier", "PASS")
        self.assertIn("read-order: FAIL, step 1 (GET /orders/7): expected status 200, got 404", self.factory("finish"))


class Remembering(FlowTest):
    @attached_only
    def test_claude_md_follows_the_flow_files(self):
        before = (self.repo / "CLAUDE.md").read_text()
        self.factory("flow", "sync")
        self.assertEqual((self.repo / "CLAUDE.md").read_text(), before)
        self.flow()
        self.database(5432)
        self.flow("check-db", writes=False, description="Look at orders", steps=[{"db": "orders-dev", "sql": "select 1", "expect": [["1"]]}])
        self.factory("flow", "sync")
        text = (self.repo / "CLAUDE.md").read_text()
        self.assertIn("Run these only when the user asks", text)
        self.assertIn("- `create-order`: Create an order and read it back (writes data)", text)
        self.assertIn("- `check-db`: Look at orders (database: orders-dev; reads only)", text)
        self.assertNotIn("127.0.0.1", text)
        self.assertIn("already up to date", self.factory("flow", "sync"))
        for path in (self.repo / ".factory/flows").iterdir():
            path.unlink()
        self.factory("flow", "sync")
        self.assertEqual((self.repo / "CLAUDE.md").read_text().strip(), before.strip())

    def test_run_with_flows_can_still_learn_rules(self):
        self.flow()
        self.build()
        self.finish()

    @attached_only
    def test_connection_details_stay_out_of_git(self):
        self.database(5432)
        self.flow()
        listed = self.git("status", "--porcelain", "-uall", ".factory")
        self.assertIn("flows/create-order.json", listed)
        self.assertNotIn("local.json", listed)


class Running(FlowTest):
    def failure(self, **changes):
        self.flow(**changes)
        done = self.sh("python3", ".factory/factory.py", "flow", "run", "create-order", ok=False)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertNotIn("Traceback", done.stderr)
        return done.stdout

    def test_passes_and_stops_the_service(self):
        self.write("src/app.txt", "new\n")
        self.flow()
        self.assertIn("PASS  create-order", self.factory("flow", "run", "create-order"))
        with socket.socket() as probe:
            self.assertNotEqual(probe.connect_ex(("127.0.0.1", self.port)), 0)

    def test_secrets_are_not_printed(self):
        out = self.failure(headers={"Authorization": "Basic ${ORDERS_TOKEN}"})
        self.assertIn("expected status 201, got 401", out)
        self.assertIn("Basic ***", out)
        self.assertNotIn("s3cret-token", out)

    def test_missing_variable_is_named(self):
        self.assertIn("NOT_SET_ANYWHERE is not set", self.failure(headers={"Authorization": "${NOT_SET_ANYWHERE}"}))

    def test_redirects_are_not_followed(self):
        self.assertIn("got 302", self.failure(steps=[{"http": "GET /moved", "expect": 200}]))

    def test_service_that_does_not_start(self):
        self.assertIn("no such luck", self.failure(start="echo no such luck; exit 1"))

    def test_stale_service_is_not_mistaken_for_this_code(self):
        other = subprocess.Popen(["python3", "src/service.py", str(self.port)], cwd=self.repo)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        deadline = time.monotonic() + 20
        while not flows.answers(f"http://127.0.0.1:{self.port}/health"):
            self.assertLess(time.monotonic(), deadline, "the service did not come up")
            time.sleep(0.1)
        self.assertIn("already answers", self.failure())
        self.write("src/app.txt", "new\n")
        self.flow(start="", steps=[{"http": "GET /health", "expect": 200}])
        self.assertIn("may not be this code", self.factory("flow", "run", "create-order"))


@unittest.skipUnless(server_programs(), "needs a Postgres server installation")
class Database(FlowTest):
    @classmethod
    def setUpClass(cls):
        cls.postgres = Postgres()
        cls.addClassCleanup(cls.postgres.stop)
        cls.postgres.sql("create table orders (sku text, status text, note text)")

    def setUp(self):
        super().setUp()
        self.postgres.sql("truncate orders")
        self.write("src/app.txt", "new\n")
        self.database(self.postgres.port)
        self.pgpass = self.temp / "home/.pgpass"
        self.pgpass.write_text("# shared databases\n" + self.postgres.pgpass_line())
        self.pgpass.chmod(0o600)

    def run_query(self, sql, expect, **step):
        """Run one database step after an order was created; returns the output."""
        flow = self.flow()
        self.flow(steps=[flow["steps"][0], {"db": "orders-dev", "sql": sql, "expect": expect, **step}])
        return self.sh("python3", ".factory/factory.py", "flow", "run", "create-order", ok=False).stdout

    def test_api_call_is_verified_in_the_database(self):
        self.env["ORDERS_SQL"] = (f"psql -Xqw -h 127.0.0.1 -p {self.postgres.port} -U app -d postgres -v sku=$SKU -v status=$STATUS "
                                  "-c \"insert into orders values ('$SKU', '$STATUS', null)\"")
        query = "select sku, status, note, 1 = 1 from orders where sku = 'A1' and :id::int = 1"
        self.assertIn("got []", self.run_query(query, [["A1", "new", None, True]]))
        self.postgres.sql("truncate orders")
        self.assertIn("PASS", self.run_query(query, [["A1", "new", None, True]], retry_seconds=15))

    def test_empty_text_is_not_null(self):
        self.assertIn('got [["", null]]', self.run_query("select '', null", [[None, None]]))

    def test_values_cannot_become_sql(self):
        rows = flows_query(self, "select :value", {"value": "x'; drop table orders; --"})
        self.assertEqual(rows, [["x'; drop table orders; --"]])

    def test_queries_cannot_write(self):
        self.postgres.sql("create sequence if not exists numbers")
        for sql in ("with gone as (delete from orders returning *) select * from gone", "select nextval('numbers')"):
            self.assertIn("read-only transaction", self.run_query(sql, []))

    def test_password_is_never_shown(self):
        out = self.factory("flow", "databases")
        self.assertEqual(out.strip(), f"host=127.0.0.1 port={self.postgres.port} database=postgres user=app")
        self.pgpass.write_text(self.postgres.pgpass_line().replace("test", "wrong"))
        out = self.run_query("select 1", [["1"]])
        self.assertIn("password authentication failed", out)
        self.assertNotIn(PASSWORD.split(":")[0], out)

    def test_readable_password_file_is_explained(self):
        self.pgpass.chmod(0o644)
        self.assertIn("chmod 600", self.factory("flow", "databases"))


def flows_query(test, sql, values):
    previous = os.environ.get("PGPASSFILE")
    os.environ["PGPASSFILE"] = str(test.pgpass)
    try:
        return flows.query({"host": "127.0.0.1", "port": test.postgres.port, "database": "postgres", "user": "app"}, sql, values)
    finally:
        os.environ.pop("PGPASSFILE")
        if previous:
            os.environ["PGPASSFILE"] = previous


class BrokenConnections(unittest.TestCase):
    def call(self, response):
        """Send `response` to one request, then reset the connection."""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def serve():
            connection, _ = listener.accept()
            connection.recv(65536)
            connection.sendall(response)
            time.sleep(0.2)
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            connection.close()
        threading.Thread(target=serve, daemon=True).start()
        return flows.call("GET", f"http://127.0.0.1:{listener.getsockname()[1]}/", {}, None)

    def test_error_responses_are_closed_even_when_the_read_fails(self):
        url = "http://localhost/"
        for failure in (None, http.client.IncompleteRead(b"part")):
            with self.subTest(failure=failure):
                response = HTTPError(url, 401, "No", {}, io.BytesIO(b"denied"))
                with (patch("flows.urllib.request.build_opener") as opener,
                      patch.object(response, "read", side_effect=failure, return_value=b"denied")):
                    opener.return_value.open.side_effect = response
                    self.assertEqual(flows.call("GET", url, {}, None)[0], 401)
                    self.assertTrue(response.closed)

    def test_refusal_keeps_its_status(self):
        self.assertEqual(self.call(b"HTTP/1.1 401 No\r\nContent-Length: 99\r\n\r\npart")[0], 401)

    def test_other_broken_answers_are_a_flow_problem(self):
        for response in (b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\npart", b"not http at all\r\n\r\n", b""):
            with self.subTest(response), self.assertRaises(flows.FlowProblem):
                self.call(response)


class Validation(unittest.TestCase):
    def problems(self, **changes):
        flow = {"name": "f", "description": "d", "writes": False, "base_url": "http://localhost:1",
                "steps": [{"http": "GET /x", "expect": 200}], **changes}
        return "; ".join(flows.flow_problems(flow, "f"))

    def test_valid(self):
        self.assertEqual(self.problems(), "")
        self.assertEqual(self.problems(base_url="https://api.staging.example.test", environment="staging"), "")

    def test_refused(self):
        def db(sql):
            return {"steps": [{"db": "d", "sql": sql, "expect": []}]}
        for changes, because in (
                ({"base_url": "https://[bad"}, "base_url"),
                ({"base_url": "http://localhost:bad"}, "base_url"),
                ({"base_url": "http://localhost:65536"}, "base_url"),
                ({"base_url": "https://api.example.test"}, "Production is not allowed"),
                ({"base_url": "https://api.example.test", "environment": "prod"}, "Production is not allowed"),
                ({"base_url": "http://user:pw@localhost"}, "must not hold credentials"),
                ({"steps": [{"http": "POST /x", "expect": 200}]}, "`writes` is false"),
                ({"steps": [{"http": "GET //evil.test/x", "expect": 200}]}, "must look like"),
                ({"steps": []}, "needs `steps`"), ({"steps": ["GET /"]}, "needs `steps`"), ({"start": "x"}, "`ready`"),
                ({"writes": None}, "`writes`"), ({"description": "a\nb"}, "one-line"), ({"name": "g"}, "file name"),
                (db("delete from x"), "must be a query"), (db("select 1; drop table x"), "single query"),
                (db("select 1 \\! id"), "single query"), (db(None), "must be a query")):
            with self.subTest(changes):
                self.assertIn(because, self.problems(**changes))


if __name__ == "__main__":
    unittest.main()
