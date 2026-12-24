# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Personalised tests: calls to a running service, checked against its database.

A flow is a file in .factory/flows/ that the user described and approved during setup. The engine runs
it, so its result doesn't rest on an agent's word. Database access is read-only, and `psql` finds the
password in ~/.pgpass by itself. Connection details live in .factory/local.json, which git ignores.
"""
import csv
import http.client
import io
import json
import os
import re
import signal
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ENVIRONMENTS = ("dev", "staging", "prod")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
FLOW_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
NULL = "\x01null\x01"  # tells SQL null from an empty string in psql's output
SECONDS_PER_CALL = 30


class FlowProblem(Exception):
    """The flow can't run as written, or a step did not give what it expects."""


# ---------------------------------------------------------------- reading flows

def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError as e:
        raise FlowProblem(f"{path} is not valid JSON: {e}")


def load_flows(folder):
    """Every flow by name. Raises FlowProblem naming everything wrong with any of them."""
    flows, problems = {}, []
    for path in sorted(Path(folder).glob("*.json")):
        flow = read_json(path, {})
        problems += [f"{path.name}: {problem}" for problem in flow_problems(flow, path.stem)]
        flows[path.stem] = flow
    if problems:
        raise FlowProblem("flows need fixing:\n  - " + "\n  - ".join(problems))
    return flows


def flow_problems(flow, file_name):
    if not isinstance(flow, dict):
        return ["must be an object"]
    problems = []
    if flow.get("name") != file_name or not FLOW_NAME.fullmatch(file_name):
        problems.append("`name` must match the file name and use lower-case letters, digits, - and _")
    if not isinstance(flow.get("description"), str) or not flow["description"].strip() or "\n" in flow["description"]:
        problems.append("needs a one-line `description`")
    if not isinstance(flow.get("writes"), bool):
        problems.append("`writes` must be true or false: does running it change data?")
    problems += service_problems(flow) + log_problems(flow.get("logs"))
    steps = flow.get("steps")
    if not isinstance(steps, list) or not steps or not all(isinstance(step, dict) for step in steps):
        return problems + ["needs `steps`, a list of http and db steps"]
    for number, step in enumerate(steps, 1):
        problems += [f"step {number}: {problem}" for problem in step_problems(step, flow)]
    return problems


def service_problems(flow):
    try:
        base = urllib.parse.urlsplit(str(flow.get("base_url", "")))
        _ = base.port  # urlsplit checks the port only when it is read
    except ValueError:
        return ["`base_url` needs a valid host and port"]
    if base.scheme not in ("http", "https") or not base.hostname:
        return ["needs `base_url`, such as http://localhost:3000"]
    if base.username or base.password:
        return ["`base_url` must not hold credentials; use a header with ${ENVIRONMENT_VARIABLE}"]
    problems = []
    if flow.get("start") and not str(flow.get("ready", "")).startswith("/"):
        problems.append("with `start`, needs `ready`: a path that answers once the service is up, such as /health")
    if flow.get("start") and base.hostname not in LOCAL_HOSTS:
        problems.append("`start` runs the service here, so `base_url` must be on localhost")
    if base.hostname not in LOCAL_HOSTS and flow.get("environment") not in ("dev", "staging"):
        problems.append("`base_url` is not on this machine, so `environment` must say dev or staging. Production is not allowed")
    return problems


def log_problems(logs):
    if logs is None:
        return []
    if not isinstance(logs, dict) or "{request_id}" not in str(logs.get("query")):
        return ["`logs` needs a `query` that contains {request_id}, so that only this run's lines are found"]
    texts = [logs.get("expect"), logs.get("reject", [])]
    if not all(isinstance(group, list) and all(isinstance(text, str) and text for text in group) for group in texts):
        return ["`logs` needs `expect`, a list of texts that must appear, and may have `reject`, a list that must not"]
    return []


def step_problems(step, flow):
    if ("http" in step) == ("db" in step):
        return ["needs either `http` or `db`"]
    if "db" in step:
        return sql_problems(step.get("sql")) + ([] if isinstance(step.get("expect"), list) and all(
            isinstance(row, list) for row in step["expect"]) else ["needs `expect`, a list of rows, each a list of values"])
    method, _, path = str(step["http"]).partition(" ")
    problems = []
    if method not in METHODS or not path.startswith("/") or path.startswith("//"):
        problems.append("`http` must look like `POST /orders`")
    if not isinstance(step.get("expect"), int):
        problems.append("needs `expect`, the status code")
    if method not in ("GET", "HEAD") and flow.get("writes") is False:
        problems.append(f"{method} may change data, but the flow says `writes` is false")
    for field in ("save", "expect_body"):
        if not all(str(json_path).startswith("$") for json_path in (
                step.get(field, {}).values() if field == "save" else step.get(field, {}))):
            problems.append(f"`{field}` uses paths such as $.id")
    return problems


def sql_problems(sql):
    """One read-only query. The transaction is read-only as well; this gives the clearer message."""
    if not isinstance(sql, str) or not re.match(r"\s*(?:select|with|values|table)\b", sql, re.I):
        return ["`sql` must be a query that starts with select, with, values or table"]
    if ";" in sql.strip().rstrip(";") or "\\" in sql:
        return ["`sql` must be a single query, without ; or \\ inside it"]
    return []


# ---------------------------------------------------------------- databases

def load_databases(local_file):
    databases = read_json(local_file, {}).get("databases", {})
    for name, database in databases.items():
        missing = [key for key in ("host", "port", "database", "user") if not database.get(key)]
        if missing:
            raise FlowProblem(f"database {name} in {local_file} needs {', '.join(missing)}")
        if database.get("environment") not in ENVIRONMENTS:
            raise FlowProblem(f"database {name} in {local_file}: `environment` must be one of {', '.join(ENVIRONMENTS)}")
    return databases


def database_for(name, databases):
    if name not in databases:
        raise FlowProblem(f"database {name!r} is not in .factory/local.json on this machine. Run `/factory setup` to add it")
    if databases[name]["environment"] == "prod":
        raise FlowProblem(f"database {name!r} is marked prod. Flows never run against production")
    return databases[name]


def password_file():
    return Path(os.environ.get("PGPASSFILE") or Path.home() / ".pgpass")


def known_databases():
    """Host, port, database and user of each ~/.pgpass entry. The password is dropped on reading."""
    path = password_file()
    if not path.exists():
        raise FlowProblem(f"there is no {path}. Create it with lines like host:port:database:user:password and `chmod 600` it")
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        fields = re.findall(r"((?:\\.|[^:\\])*)(?::|$)", line)
        if line.strip() and not line.startswith("#") and len(fields) >= 5:
            entries.append([re.sub(r"\\(.)", r"\1", field) for field in fields[:4]])
    return entries


def password_file_problem():
    path = password_file()
    if path.exists() and path.stat().st_mode & 0o077:
        return f"{path} can be read by others, so psql ignores it. Run: chmod 600 {path}"
    return None


def query(database, sql, values):
    """Rows as lists of text, with None for null. Raises FlowProblem with psql's own message."""
    used = {name: value for name, value in values.items() if re.search(rf"(?<![:\w]):{re.escape(name)}\b", sql)}
    if used:  # psql quotes :'name' itself, so a value can't become SQL
        sql = re.sub(rf"(?<![:\w]):({'|'.join(map(re.escape, used))})\b", r":'\1'", sql)
    script = f"BEGIN READ ONLY;\nSET LOCAL statement_timeout = '{SECONDS_PER_CALL}s';\n{sql.strip().rstrip(';')}\n;\nROLLBACK;\n"
    command = ["psql", "-X", "-q", "-w", "--csv", "-t", "-P", f"null={NULL}", "-v", "ON_ERROR_STOP=1"]
    for name, value in used.items():
        command += ["-v", f"{name}={value}"]
    command += ["-h", str(database["host"]), "-p", str(database["port"]), "-U", database["user"], "-d", database["database"], "-f", "-"]
    try:
        done = subprocess.run(command, input=script, capture_output=True, text=True, timeout=SECONDS_PER_CALL + 15,
                              env=dict(os.environ, PGCONNECT_TIMEOUT="10"))
    except FileNotFoundError:
        raise FlowProblem("psql is not installed")
    except subprocess.TimeoutExpired:
        raise FlowProblem("the database did not answer in time")
    if done.returncode:
        raise FlowProblem("psql: " + (done.stderr.strip() or f"exit {done.returncode}"))
    return [[None if value == NULL else value for value in row] for row in csv.reader(io.StringIO(done.stdout))]


def as_psql_text(value):
    """A value from a flow file the way psql prints it."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "t" if value else "f"
    return value if isinstance(value, str) else json.dumps(value)


# ---------------------------------------------------------------- logs

def missing_from_logs(logs, request_id, lines):
    """What keeps these log lines from proving the flow, as a list of reasons."""
    if not any(request_id in line for line in lines):
        return [f"no line carries the request id {request_id}"]
    return ([f"{text!r} was not logged" for text in logs["expect"] if not any(text in line for line in lines)]
            + [f"{text!r} was logged" for text in logs.get("reject", []) if any(text in line for line in lines)])


# ---------------------------------------------------------------- http

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # a redirect is an answer to check, and following it could leave the allowed host


def call(method, url, headers, body):
    data = None if body is None else json.dumps(body).encode()
    if data is not None:
        headers = {"Content-Type": "application/json", **headers}
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    handlers = [NoRedirect]
    if urllib.parse.urlsplit(url).hostname in LOCAL_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=SECONDS_PER_CALL) as response:
            return response.status, response.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        with e:
            try:
                return e.code, e.read().decode(errors="replace")
            except (OSError, http.client.HTTPException):  # a service may refuse a request without reading all of it
                return e.code, "(the connection closed before the whole response arrived)"
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise FlowProblem(f"{method} {url}: {getattr(e, 'reason', e)}")


def pick(document, json_path):
    """The value at a path such as $.items[0].id."""
    value = document
    for key, index in re.findall(r"\.([^.\[\]]+)|\[(\d+)\]", json_path[1:]):
        try:
            value = value[key] if key else value[int(index)]
        except (KeyError, IndexError, TypeError):
            raise FlowProblem(f"the response has no {json_path}")
    return value


# ---------------------------------------------------------------- running

class FlowRun:
    def __init__(self, flow, databases):
        self.flow, self.databases = flow, databases
        self.request_id = f"factory-{uuid.uuid4()}"
        self.values = {"request_id": self.request_id}
        self.secrets = set()

    def fill(self, template):
        """Put saved values ({id}) and environment variables (${TOKEN}) into any text in a step."""
        if isinstance(template, dict):
            return {key: self.fill(value) for key, value in template.items()}
        if isinstance(template, list):
            return [self.fill(value) for value in template]
        if not isinstance(template, str):
            return template
        return re.sub(r"\$\{(\w+)\}|\{(\w+)\}", self.fill_one, template)

    def fill_one(self, match):
        variable, saved = match.groups()
        if saved:
            return str(self.values[saved]) if saved in self.values else match.group(0)
        if not os.environ.get(variable):
            raise FlowProblem(f"environment variable {variable} is not set")
        self.secrets.add(os.environ[variable])
        return os.environ[variable]

    def hide_secrets(self, text):
        for secret in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(secret, "***")
        return text

    def http_step(self, step):
        method, _, path = step["http"].partition(" ")
        path = re.sub(r"\{(\w+)\}", lambda match: urllib.parse.quote(str(self.values[match.group(1)]), safe="")
                      if match.group(1) in self.values else match.group(0), path)
        headers = self.fill({**self.flow.get("headers", {}), **step.get("headers", {})})
        headers[self.flow.get("request_id_header", "X-Request-Id")] = self.request_id
        status, text = call(method, self.flow["base_url"].rstrip("/") + path, headers, self.fill(step.get("body")))
        if status != step["expect"]:
            raise FlowProblem(f"expected status {step['expect']}, got {status}: {text[:500]}")
        if step.get("save") or step.get("expect_body"):
            try:
                document = json.loads(text)
            except ValueError:
                raise FlowProblem(f"the response is not JSON: {text[:200]}")
            for json_path, expected in step.get("expect_body", {}).items():
                actual = pick(document, json_path)
                if actual != self.fill(expected):
                    raise FlowProblem(f"{json_path}: expected {json.dumps(expected)}, got {json.dumps(actual)[:300]}")
            for name, json_path in step.get("save", {}).items():
                self.values[name] = pick(document, json_path)

    def db_step(self, step):
        """Ask until the rows match or the time is up, because a service may write after it answers."""
        database = database_for(step["db"], self.databases)
        expected = [[as_psql_text(self.fill(value)) for value in row] for row in step["expect"]]
        deadline = time.monotonic() + step.get("retry_seconds", 0)
        while True:
            rows = query(database, step["sql"], {name: as_psql_text(value) for name, value in self.values.items() if value is not None})
            if rows == expected:
                return
            if time.monotonic() >= deadline:
                raise FlowProblem(f"expected rows {json.dumps(expected)}, got {json.dumps(rows)[:500]}")
            time.sleep(0.5)

    def run_steps(self, say):
        for number, step in enumerate(self.flow["steps"], 1):
            label = step["http"] if "http" in step else f"database {step['db']}"
            try:
                self.http_step(step) if "http" in step else self.db_step(step)
            except FlowProblem as e:
                raise FlowProblem(self.hide_secrets(f"step {number} ({label}): {e}"))
            say(f"  ok  step {number}: {label}")


def answers(url):
    try:
        return call("GET", url, {}, None)[0] < 500
    except FlowProblem:
        return False


def start_service(flow, root, log):
    """Start the service from the code as it is now. Refuses when another one would answer in its place."""
    url = flow["base_url"].rstrip("/") + flow["ready"]
    if answers(url):
        raise FlowProblem(f"something already answers at {url}, so the flow would test that instead of this code. Stop it first")
    with open(log, "wb") as output:
        process = subprocess.Popen(flow["start"], shell=True, cwd=root, stdout=output, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + flow.get("ready_seconds", 60)
    while not answers(url):
        if process.poll() is not None or time.monotonic() > deadline:
            stop_group(process)
            last_lines = "\n".join(Path(log).read_text(errors="replace").splitlines()[-15:])
            raise FlowProblem(f"the service did not come up at {url}. Its last output:\n{last_lines}")
        time.sleep(0.2)
    return process


def stop_group(process):
    """End a command and everything it left running, such as a server started in the background."""
    for sig, grace in ((signal.SIGTERM, 2), (signal.SIGKILL, 2)):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):  # macOS reports a group of zombies as not permitted
            break
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            process.poll()
            try:
                os.killpg(process.pid, 0)
            except (ProcessLookupError, PermissionError):
                break
            time.sleep(0.05)
    process.wait()


def run_flow(flow, databases, root, log_folder, say=print):
    """Run one flow and return its result. Problems end up in the result, not as an exception."""
    run, process, problem = FlowRun(flow, databases), None, None
    log_folder.mkdir(parents=True, exist_ok=True)
    began = time.time()
    say(f"{flow['name']}: {flow['description']}")
    try:
        for step in flow["steps"]:
            if "db" in step:
                database_for(step["db"], databases)
        if flow.get("start"):
            process = start_service(flow, root, log_folder / f"flow-{flow['name']}.log")
        run.run_steps(say)
    except FlowProblem as e:
        problem = str(e)
    finally:
        if process:
            stop_group(process)
    say(f"{'FAIL' if problem else 'PASS'}  {flow['name']}" + (f"\n      {problem}" if problem else ""))
    return {"name": flow["name"], "pass": problem is None, "problem": problem, "request_id": run.request_id,
            "began": began, "ended": time.time(), "tests_this_code": bool(flow.get("start")), "base_url": flow["base_url"]}
