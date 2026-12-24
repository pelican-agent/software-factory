# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""A throwaway Postgres on a free local port that insists on a password, as a shared dev database would."""
import glob
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

PASSWORD = "only-for-this-test:\\1"


def server_programs():
    """The folder with initdb and pg_ctl, or None. Linux packages keep it off the PATH."""
    on_path = shutil.which("initdb")
    folders = ([os.path.dirname(on_path)] if on_path else []) + sorted(glob.glob("/usr/lib/postgresql/*/bin"), reverse=True)
    return next((Path(folder) for folder in folders if (Path(folder) / "pg_ctl").exists()), None) if shutil.which("psql") else None


class Postgres:
    def __init__(self):
        self.folder = Path(tempfile.mkdtemp())
        self.programs = server_programs()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        password_file = self.folder / "password"
        password_file.write_text(PASSWORD)
        self.command("initdb", "-D", self.folder / "data", "-U", "app", "--auth=scram-sha-256", f"--pwfile={password_file}", "--no-sync")
        options = f"-p {self.port} -c listen_addresses=127.0.0.1 -c unix_socket_directories='' -c fsync=off"
        self.command("pg_ctl", "-D", self.folder / "data", "-w", "-l", self.folder / "log", "-o", options, "start")

    def command(self, program, *args):
        subprocess.run([self.programs / program, *args], check=True, stdout=subprocess.DEVNULL, env={**os.environ, "LC_ALL": "C"})

    def pgpass_line(self):
        escaped = PASSWORD.replace("\\", "\\\\").replace(":", "\\:")
        return f"127.0.0.1:{self.port}:postgres:app:{escaped}\n"

    def sql(self, statement):
        done = subprocess.run(["psql", "-XqAtw", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", str(self.port), "-U", "app",
                               "-d", "postgres", "-c", statement], check=True, capture_output=True, text=True,
                              env={**os.environ, "PGPASSWORD": PASSWORD})
        return done.stdout.strip()

    def stop(self):
        self.command("pg_ctl", "-D", self.folder / "data", "-m", "immediate", "stop")
        shutil.rmtree(self.folder, ignore_errors=True)
