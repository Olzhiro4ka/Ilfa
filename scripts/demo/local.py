#!/usr/bin/env python3
"""Local-only Compose lifecycle. Destruction is limited to explicitly owned projects."""

import argparse
import fcntl
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".demo"
os.chdir(ROOT)


def run(command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


def free_port(preferred):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", preferred))
        return sock.getsockname()[1]


def generate(path, port):
    # Reuse bootstrap, never rotate an existing environment.
    if not path.exists():
        run(["sh", "infra/bootstrap/local-env.sh", str(path)])
        with path.open("a") as stream:
            stream.write(f"ILFA_HTTP_PORT={port}\n")
            stream.write(f"ILFA_PUBLIC_ORIGIN=http://localhost:{port}\n")
    path.chmod(0o600)


def values(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)


def compose(path, project):
    # Host developer variables must not override the generated container network URL.
    env = os.environ.copy()
    for key in values(path):
        env.pop(key, None)
    return ["docker", "compose", "--env-file", str(path), "-p", project], env


def up(path, project):
    command, env = compose(path, project)
    port = int(values(path)["ILFA_HTTP_PORT"])
    ids = run(command + ["ps", "-q", "frontend"], env=env, capture_output=True, text=True).stdout
    if not ids.strip():
        for attempt in range(20):
            try:
                free_port(port)
                break
            except OSError:
                if attempt == 19:
                    raise RuntimeError(
                        f"Port {port} is occupied. Free it or change ILFA_HTTP_PORT and ILFA_PUBLIC_ORIGIN in {path}."
                    ) from None
                time.sleep(0.5)
    run(command + ["up", "-d", "--build", "--wait", "--wait-timeout", "300"], env=env)
    # Check both production frontend and protected API through the same origin.
    from urllib.request import urlopen

    origin = values(path)["ILFA_PUBLIC_ORIGIN"]
    with urlopen(origin + "/api/v1/session", timeout=10) as response:
        assert json.load(response) == {"role": "operator"}
    print(f"Cabinet ready: {origin} (LOCAL operator authorization; DEMO delivery)", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "status", "stop", "check", "reset"])
    action = parser.parse_args().action
    for executable in ["docker", "openssl"]:
        if not shutil.which(executable):
            raise RuntimeError(f"{executable} is required; install it and retry make demo.")
    run(["docker", "compose", "version"], stdout=subprocess.DEVNULL)
    try:
        run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        raise RuntimeError(
            "Docker daemon unavailable. Start Docker Desktop and retry make demo."
        ) from None
    STATE.mkdir(mode=0o700, exist_ok=True)
    STATE.chmod(0o700)
    if action in {"start", "stop", "reset"}:
        lock = (STATE / "lifecycle.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(
                "Another demo lifecycle command is running; wait and retry."
            ) from None
    path = STATE / "runtime.env"
    project_file = STATE / "project"
    if not project_file.exists() and action != "check":
        project_file.write_text("ilfa-local-" + secrets.token_hex(4))
    project = project_file.read_text().strip() if action != "check" else "ilfa-local-check"
    if not project.startswith("ilfa-local-") or not project[11:].isalnum():
        raise RuntimeError("Invalid local project marker; refusing to operate.")
    if action == "check":
        if not shutil.which("npm"):
            raise RuntimeError(
                "Node.js 24/npm required for browser acceptance. Install, then cd frontend && npm ci && npx playwright install chromium."
            )
        # A new project AND free port on every run; finally cleans only this run.
        project = "ilfa-a10-" + uuid4().hex[:12]
        with tempfile.TemporaryDirectory(prefix="ilfa-a10-") as directory:
            path = Path(directory) / "runtime.env"
            generate(path, free_port(0))
            command, env = compose(path, project)
            try:
                up(path, project)
                run(
                    [
                        sys.executable,
                        "infra/bootstrap/compose-smoke.py",
                        "--env-file",
                        str(path),
                        "--project",
                        project,
                        "--origin",
                        values(path)["ILFA_PUBLIC_ORIGIN"],
                        "--recovery",
                    ],
                    env=env,
                )
                # Browser acceptance gets another empty database, never reuses API fixtures.
                run(command + ["down", "-v", "--remove-orphans"], env=env)
                up(path, project)
                generated = Path(directory) / "fixtures"
                generated.mkdir()
                image = run(
                    [
                        "docker",
                        "inspect",
                        "--format",
                        "{{.Image}}",
                        run(
                            command + ["ps", "-q", "api"], capture_output=True, text=True
                        ).stdout.strip(),
                    ],
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--user",
                        "0",
                        "--entrypoint",
                        "uv",
                        "-v",
                        f"{ROOT}:/repo:ro",
                        "-v",
                        f"{generated}:/output",
                        image,
                        "run",
                        "--no-project",
                        "--with",
                        "xlwt==1.3.0",
                        "python",
                        "/repo/scripts/demo/generate.py",
                        "/output",
                    ]
                )
                browser_env = env | {
                    "ILFA_A10_URL": values(path)["ILFA_PUBLIC_ORIGIN"],
                    "ILFA_A10_RETURN_XLS": str(generated / "return.xls"),
                }
                run(
                    ["npm", "run", "test:a10", "--", "--reporter=list,html"],
                    cwd=ROOT / "frontend",
                    env=browser_env,
                )
                query = [
                    "exec",
                    "-T",
                    "postgres",
                    "psql",
                    "-U",
                    "ilfa",
                    "-d",
                    "ilfa",
                    "-XAtc",
                    "SELECT (SELECT count(*) FROM visits), (SELECT count(*) FROM campaigns)",
                ]
                before = run(command + query, env=env, capture_output=True, text=True).stdout
                run(command + ["stop"], env=env)
                up(path, project)
                after = run(command + query, env=env, capture_output=True, text=True).stdout
                assert before == after and int(before.split("|")[0]) == 2
                print("Stop/start persistence verified for visits and campaigns")

            finally:
                run(command + ["down", "-v", "--remove-orphans"], env=env)
        return
    if action == "start" and not path.exists():
        try:
            port = free_port(8080)
        except OSError:
            port = free_port(8082)
        generate(path, port)
    if not path.exists():
        raise RuntimeError("Demo not prepared. Run make demo first.")
    command, env = compose(path, project)
    if action == "start":
        up(path, project)
        seed_marker = STATE / "seed.complete"
        if not seed_marker.exists():
            run(
                [
                    sys.executable,
                    "infra/bootstrap/compose-smoke.py",
                    "--env-file",
                    str(path),
                    "--project",
                    project,
                    "--origin",
                    values(path)["ILFA_PUBLIC_ORIGIN"],
                    "--seed",
                ],
                env=env,
            )
            seed_marker.touch(mode=0o600)
        print("Demo ready: " + values(path)["ILFA_PUBLIC_ORIGIN"])
    elif action == "status":
        run(command + ["ps", "-a"], env=env)
        print(values(path)["ILFA_PUBLIC_ORIGIN"])
    elif action == "stop":
        run(command + ["stop"], env=env)
    else:
        if input(f"Type {project} to delete ONLY this demo and its volumes: ") != project:
            raise RuntimeError("Reset cancelled; no data removed.")
        run(command + ["down", "-v", "--remove-orphans"], env=env)
        path.unlink()
        project_file.unlink()
        (STATE / "seed.complete").unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.CalledProcessError, OSError, AssertionError) as error:
        print(
            f"Demo failed: {error}\nCheck make demo-status and Docker Desktop; no existing volumes were reset.",
            file=sys.stderr,
        )
        sys.exit(1)
