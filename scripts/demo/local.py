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
    command = ["docker", "compose", "--env-file", str(path), "-p", project]
    if env.get("ILFA_MODEL_DIRECTORY"):
        command += ["-f", "compose.yaml", "-f", "compose.clinical.yaml"]
        env.setdefault("ILFA_MODEL_UID", str(os.getuid()))
        env.setdefault("ILFA_MODEL_GID", str(os.getgid()))
    return command, env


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
    run(command + ["build", "api", "frontend"], env=env)
    run(command + ["up", "-d", "--no-build", "--wait", "--wait-timeout", "300"], env=env)
    # Check both production frontend and protected API through the same origin.
    from urllib.request import Request, urlopen

    origin = values(path)["ILFA_PUBLIC_ORIGIN"]
    request = Request(
        origin + "/api/v1/session/demo-login", data=b'{"employee_id":"local-operator"}',
        headers={"Origin": origin, "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=10) as response:
        assert json.load(response)["role"] == "operator"
    print(f"Cabinet ready: {origin} (LOCAL operator authorization; DEMO delivery)", flush=True)


STATE_TABLES = (
    "patients", "visits", "visit_services", "imports", "import_files", "import_source_files",
    "analytics_snapshot", "campaigns", "campaign_audience", "messaging_consents",
    "messages", "message_provider_events", "staff_audit",
    "invitation_reviews", "invitation_review_history",
)

OBJECT_FINGERPRINT = """
import hashlib
from app.ingestion.storage import S3Storage
store = S3Storage()
objects = store.client.get_paginator('list_objects_v2')
sha = hashlib.sha256()
for page in objects.paginate(Bucket=store.bucket):
    for item in page.get('Contents', []):
        key = item['Key']
        with store.client.get_object(Bucket=store.bucket, Key=key)['Body'] as body:
            sha.update(key.encode() + b':' + hashlib.sha256(body.read()).digest())
print(sha.hexdigest())
"""


def state_fingerprint(command, env):
    query = " UNION ALL ".join(
        f"SELECT '{table}', count(*), md5(coalesce(string_agg(to_jsonb(entry)::text, "
        f"',' ORDER BY to_jsonb(entry)::text), '')) FROM {table} entry" for table in STATE_TABLES
    )
    postgres = run(command + [
        "exec", "-T", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-U", "ilfa", "-d", "ilfa", "-XAtc", query,
    ], env=env, capture_output=True, text=True).stdout
    objects = run(command + [
        "exec", "-T", "api", "python", "-c", OBJECT_FINGERPRINT,
    ], env=env, capture_output=True, text=True).stdout
    assert "visits|3|" in postgres, "Expected two campaign visits and one contact visit"
    assert "campaigns|0|" not in postgres, "Expected a campaign from browser acceptance"
    assert any(
        line.startswith("invitation_reviews|") and not line.startswith("invitation_reviews|0|")
        for line in postgres.splitlines()
    ), "Expected a review from browser acceptance"
    return postgres, objects


def verify_persistence(command, env, path, project, directory):
    before = state_fingerprint(command, env)
    run(command + ["stop"], env=env)
    up(path, project)
    assert state_fingerprint(command, env) == before
    run(command + ["restart", "postgres", "s3", "redis", "api", "worker", "frontend"], env=env)
    run(command + ["up", "-d", "--wait", "--force-recreate", "api", "worker", "frontend"], env=env)
    assert state_fingerprint(command, env) == before
    print("PostgreSQL records and S3 object hashes match after stop/start, restart and recreation", flush=True)

    run(command + ["stop"], env=env)
    run(command + ["up", "-d", "--wait", "postgres"], env=env)
    archived = Path(directory) / "backup"
    script = ROOT / "scripts/demo/backup.py"
    run([sys.executable, str(script), "backup", "--env-file", str(path), "--project", project, str(archived)], env=env)
    restored = "ilfa-restore-" + uuid4().hex[:12]
    restore_path = Path(directory) / "restore.env"
    generate(restore_path, free_port(0))
    restore_command, restore_env = compose(restore_path, restored)
    try:
        run([sys.executable, str(script), "restore", "--env-file", str(restore_path),
             "--project", restored, str(archived)], env=restore_env)
        up(restore_path, restored)
        assert state_fingerprint(restore_command, restore_env) == before
        print("PostgreSQL and S3 backup restored and verified in a separate Compose project", flush=True)
    finally:
        run(restore_command + ["down", "-v", "--remove-orphans"], env=restore_env)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "status", "stop", "toggle", "check", "reset", "seed", "seed-invitations"])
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
    if action in {"start", "stop", "toggle", "reset", "seed", "seed-invitations"}:
        lock = (STATE / "lifecycle.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(
                "Another demo lifecycle command is running; wait and retry."
            ) from None
    path = STATE / "runtime.env"
    project_file = STATE / "project"
    if action != "check":
        volumes = run(
            ["docker", "volume", "ls", "--filter", "label=com.docker.compose.volume=postgres",
             "--format", "{{.Name}}"], capture_output=True, text=True,
        ).stdout.splitlines()
        existing = sorted(name for name in volumes if name.startswith("ilfa-local-"))
        new_isolated = action in {"start", "toggle"} and os.getenv("ILFA_DEMO_NEW_ISOLATED") == "1"
        if project_file.exists() != path.exists() or (
            not project_file.exists() and existing and not new_isolated
        ):
            raise RuntimeError(
                "Local demo binding is incomplete. Restore .demo/project and .demo/runtime.env "
                "from the same backup. Existing local PostgreSQL volumes: "
                + (", ".join(existing) or "none detected")
            )
        if not project_file.exists() and action not in {"start", "toggle"}:
            raise RuntimeError("Demo not initialized; run make demo.")
    project = project_file.read_text().strip() if project_file.exists() and action != "check" else None
    if project is not None and (not project.startswith("ilfa-local-") or not project[11:].isalnum()):
        raise RuntimeError("Invalid local project marker; refusing to operate.")
    if action == "toggle":
        action = "start"
        if project:
            command, env = compose(path, project)
            active = run(
                [*command, "--profile", "*", "ps", "-q"], env=env,
                capture_output=True, text=True,
            ).stdout.strip()
            if active:
                action = "stop"

    if action == "check":
        if not shutil.which("npm") or not shutil.which("uv"):
            raise RuntimeError(
                "Node.js 24/npm and uv required for acceptance. Install, then cd frontend && npm ci && npx playwright install chromium."
            )
        # A new project AND free port on every run; finally cleans only this run.
        project = "ilfa-a10-" + uuid4().hex[:12]
        with tempfile.TemporaryDirectory(prefix="ilfa-a10-") as directory:
            path = Path(directory) / "runtime.env"
            generate(path, free_port(0))
            private_model = Path(directory) / "model"
            run(["uv", "run", "--locked", "--group", "ml", "python", "-m",
                 "app.clinical_ml.model_store", "synthetic", str(private_model / "model.joblib")],
                cwd=ROOT / "backend")
            os.environ["ILFA_MODEL_DIRECTORY"] = str(private_model)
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
                run(["uv", "run", "--no-project", "--with", "xlwt==1.3.0",
                     "scripts/demo/generate.py", str(generated)])
                browser_env = env | {
                    "ILFA_A10_URL": values(path)["ILFA_PUBLIC_ORIGIN"],
                    "ILFA_E2E_CLINICAL": "1",
                    "ILFA_A10_RETURN_XLS": str(generated / "return.xls"),
                    "ILFA_CONTACT_XLS": str(generated / "contact.xls"),
                }
                run(
                    ["npm", "run", "test:a10", "--", "--reporter=list,html"],
                    cwd=ROOT / "frontend",
                    env=browser_env,
                )
                verify_persistence(command, env, path, project, directory)
            finally:
                run(command + ["down", "-v", "--remove-orphans"], env=env)
        return
    if project is None:
        try:
            port = free_port(8080)
        except OSError:
            port = free_port(8000)
        project = "ilfa-local-" + secrets.token_hex(4)
        generate(path, port)
        project_file.write_text(project + "\n")
        project_file.chmod(0o600)
    elif action != "stop":
        attached = set(run(
            ["docker", "volume", "ls", "--filter", f"label=com.docker.compose.project={project}",
             "--format", "{{.Name}}"], capture_output=True, text=True,
        ).stdout.splitlines())
        missing = {f"{project}_{name}" for name in ("postgres", "s3", "redis")} - attached
        if missing:
            raise RuntimeError(
                "Expected demo volumes are missing: " + ", ".join(sorted(missing))
                + ". Check Docker context and recover the original binding or restore into a fresh project."
            )

    command, env = compose(path, project)
    if action == "start":
        up(path, project)
    elif action == "seed":
        run(
            [sys.executable, "infra/bootstrap/compose-smoke.py", "--env-file", str(path),
             "--project", project, "--origin", values(path)["ILFA_PUBLIC_ORIGIN"], "--seed"], env=env,
        )
    elif action == "seed-invitations":
        with (ROOT / "scripts/demo/invitations.py").open() as source:
            run(command + ["exec", "-T", "api", "python", "-"], env=env, stdin=source)
    elif action == "status":
        run(command + ["ps", "-a"], env=env)
        print(values(path)["ILFA_PUBLIC_ORIGIN"])
    elif action == "stop":
        run(command + ["--profile", "*", "stop"], env=env)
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
