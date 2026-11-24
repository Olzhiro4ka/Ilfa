#!/usr/bin/env python3
"""Run on a disposable, synthetic-only Compose project after up --build --wait."""

import argparse
import json
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures/synthetic"
parser = argparse.ArgumentParser()
parser.add_argument("--env-file", required=True)
parser.add_argument("--project", required=True)
parser.add_argument("--origin", default="http://localhost:8080")
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--recovery", action="store_true")
mode.add_argument("--full-upload", action="store_true")
args = parser.parse_args()
compose = ["docker", "compose", "--env-file", args.env_file, "-p", args.project]


def run(command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


def sql(query):
    return run(
        compose
        + [
            "exec",
            "-T",
            "postgres",
            "psql",
            "-XAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "ilfa",
            "-d",
            "ilfa",
            "-c",
            query,
        ],
        capture_output=True,
        text=True,
    ).stdout.strip()


def request(path, *, method="GET", body=None, headers=None):
    with urlopen(
        Request(
            args.origin + path,
            method=method,
            data=body,
            headers={"Origin": args.origin, **(headers or {})},
        ),
        timeout=30,
    ) as response:
        return json.load(response)


def eventually(check, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(1)
    raise TimeoutError("Integration check timed out")


def accept_import(files):
    assert request(
        "/api/v1/session",
        headers={"Authorization": "Bearer bogus", "X-Ilfa-Role": "admin"},
    ) == {"role": "operator"}
    batch_id = UUID(request("/api/v1/imports", method="POST")["import_id"])
    path = f"/api/v1/imports/{batch_id}"
    boundary = uuid4().hex
    body = bytearray()
    for name, content in files:
        body.extend(
            f'--{boundary}\r\nContent-Disposition: form-data; name="files"; '
            f'filename="{name}"\r\nContent-Type: application/vnd.ms-excel\r\n\r\n'.encode()
        )
        body.extend(content)
        body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode())
    request(
        f"{path}/files",
        method="POST",
        body=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )

    request(f"{path}/finalize", method="POST")
    return batch_id, path


def crash_and_recover(batch_id):
    lock_key = uuid4().hex
    # Lock the import worker's advisory lock, while accepting and publishing
    # the already committed job through its regular outbox.
    locker = subprocess.Popen(
        compose
        + [
            "exec",
            "-T",
            "postgres",
            "psql",
            "-Xq",
            "-U",
            "ilfa",
            "-d",
            "ilfa",
            "-c",
            f"/* {lock_key} */ SELECT pg_advisory_xact_lock(hashtextextended("
            "(SELECT source_system FROM imports WHERE id="
            f"'{batch_id}'), 0)), pg_sleep(300)",
        ],
        stdout=subprocess.DEVNULL,
    )
    query = (
        "SELECT count(*) FROM jobs j JOIN import_files f ON j.id=f.job_id "
        f"WHERE f.import_id='{batch_id}'"
    )
    try:
        eventually(
            lambda: (
                sql(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event='PgSleep' "
                    f"AND query LIKE '%{lock_key}%'"
                )
                == "1"
            ),
            timeout=15,
        )
        run(compose + ["start", "worker"], stdout=subprocess.DEVNULL)
        eventually(lambda: int(sql(query + " AND j.status='running'")) > 0, timeout=30)
        run(compose + ["stop", "-t", "0", "worker"], stdout=subprocess.DEVNULL)
    finally:
        locker.terminate()
        locker.wait()
        sql(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            f"WHERE wait_event='PgSleep' AND query LIKE '%{lock_key}%'"
        )
        run(compose + ["start", "worker"], stdout=subprocess.DEVNULL)
    eventually(
        lambda: int(sql(query + " AND j.status='succeeded' AND j.attempts>1")) > 0
    )
    print("Redis worker recovery verified after lease expiry")


def restore_database(batch_id):
    service = run(
        compose + ["ps", "-q", "postgres"], capture_output=True, text=True
    ).stdout.strip()
    image = run(
        ["docker", "inspect", "--format", "{{.Config.Image}}", service],
        capture_output=True,
        text=True,
    ).stdout.strip()
    instance = f"ilfa-a07-restore-{uuid4().hex}"
    query = (
        "SELECT version_num, (SELECT count(*) FROM visits), "
        "(SELECT count(*) FROM import_files "
        f"WHERE import_id='{batch_id}') FROM alembic_version"
    )
    expected = sql(query)
    with tempfile.TemporaryFile() as dump:
        run(
            compose
            + ["exec", "-T", "postgres", "pg_dump", "-U", "ilfa", "-Fc", "ilfa"],
            stdout=dump,
        )
        dump.seek(0)
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                instance,
                "--network",
                "none",
                "-e",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                "-e",
                "POSTGRES_USER=ilfa",
                "-e",
                "POSTGRES_DB=ilfa",
                image,
            ],
            stdout=subprocess.DEVNULL,
        )
        try:
            eventually(
                lambda: (
                    subprocess.run(
                        [
                            "docker",
                            "exec",
                            instance,
                            "pg_isready",
                            "-h",
                            "127.0.0.1",
                            "-U",
                            "ilfa",
                        ],
                        stdout=subprocess.DEVNULL,
                    ).returncode
                    == 0
                ),
                timeout=60,
            )
            run(
                [
                    "docker",
                    "exec",
                    "-i",
                    instance,
                    "pg_restore",
                    "--exit-on-error",
                    "-U",
                    "ilfa",
                    "-d",
                    "ilfa",
                ],
                stdin=dump,
            )
            restored = run(
                [
                    "docker",
                    "exec",
                    instance,
                    "psql",
                    "-XAt",
                    "-U",
                    "ilfa",
                    "-d",
                    "ilfa",
                    "-c",
                    query,
                ],
                capture_output=True,
                text=True,
            ).stdout.strip()
            assert expected == restored and restored.endswith("|1|3")
        finally:
            run(["docker", "rm", "-fv", instance], stdout=subprocess.DEVNULL)
    print("PostgreSQL backup restored to a separate instance")


def check_full_upload():
    size = 8 * 1024 * 1024
    content = (FIXTURES / "normal.xls").read_bytes().ljust(size - 16, b"\0") + uuid4().bytes
    _, path = accept_import((f"synthetic-{index}.xls", content) for index in range(8))

    def completed():
        progress = request(path)
        if progress["status"] not in {"completed", "completed_with_errors"}:
            return None
        return progress

    progress = eventually(completed)
    assert progress["total"] == 8 and progress["pending"] == 0
    assert progress["imported"] + progress["duplicate"] + progress["needs_review"] == 8
    eventually(lambda: request(path)["analytics_state"] == "ready")
    print("Full upload verified: eight XLS files, 64 MiB of synthetic content")


def check_smoke():
    assert sql("SELECT count(*) FROM imports") == "0", "Use a fresh synthetic database"
    if args.recovery:
        run(compose + ["stop", "worker"], stdout=subprocess.DEVNULL)
    try:
        names = ("normal.xls", "exact_duplicate.xls", "corrupted.xls")
        batch, path = accept_import(
            (name, (FIXTURES / name).read_bytes()) for name in names
        )
        if args.recovery:
            crash_and_recover(batch)

        def completed():
            progress = request(path)
            return progress if progress["status"] == "completed_with_errors" else None

        progress = eventually(completed)
        assert (progress["imported"], progress["duplicate"], progress["rejected"]) == (
            1,
            1,
            1,
        )
        eventually(lambda: request(path)["analytics_state"] == "ready")
        print("Compose smoke verified: auth, XLS, PostgreSQL, S3, Redis and dbt")
        restore_database(batch)
    finally:
        if args.recovery:
            run(compose + ["start", "worker"], stdout=subprocess.DEVNULL)


if args.full_upload:
    check_full_upload()
else:
    check_smoke()
