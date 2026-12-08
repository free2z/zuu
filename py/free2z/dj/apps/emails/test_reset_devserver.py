"""The documented local server executes the supported synchronous reset path."""

import os
from pathlib import Path
import shlex
import signal
import socket
import subprocess
import sys
import time

import pytest
import requests
from django.db import connection


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["documented", "unsupported-asgi", "unsupported-threaded", "unsupported-reloader"])
def test_documented_server_reset_execution(tmp_path, mode):
    app = Path(__file__).resolve().parents[3]
    line = next(line for line in (app / "README.md").read_text().splitlines()
                if line.startswith("python ") and " runserver " in line)
    command = shlex.split(line)
    command[0] = sys.executable
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command[command.index("runserver") + 1] = f"127.0.0.1:{port}"
    if mode == "unsupported-asgi":
        command.remove("--noasgi")
    elif mode == "unsupported-threaded":
        command.remove("--nothreading")
    elif mode == "unsupported-reloader":
        command.remove("--noreload")
    database = connection.settings_dict
    environment = dict(os.environ, DJANGO_SETTINGS_MODULE="dj.free2z.dev_settings",
                       DBNAME=database["NAME"], PYTHONPATH=str(app), PYTHONUNBUFFERED="1")
    # pytest's migrated database is isolated; this subprocess never sees a live DB.
    with (tmp_path / "server.log").open("w+") as log:
        process = subprocess.Popen(command, cwd=app, env=environment, stdout=log, stderr=log, start_new_session=True)
        try:
            deadline = time.monotonic() + 45
            while True:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.2):
                        break
                except OSError:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        log.seek(0)
                        pytest.fail("development server did not start: " + log.read())
                    time.sleep(.05)
            response = requests.post(
                f"http://127.0.0.1:{port}/api/emails/reset-password",
                json={"email": "unregistered-devserver-fixture@example.invalid"}, timeout=50,
            )
            assert response.status_code == (200 if mode == "documented" else 503), response.text
            if mode == "documented":
                assert "If that email is registered and confirmed" in response.json()["message"]
        finally:
            # The autoreloader owns a child; terminate only this test's process group.
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
