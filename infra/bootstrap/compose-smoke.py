#!/usr/bin/env python3
"""Run on a disposable, synthetic-only Compose project after up --build --wait."""

import argparse
import json
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures/synthetic"
parser = argparse.ArgumentParser()
parser.add_argument("--env-file", required=True)
parser.add_argument("--project", required=True)
parser.add_argument("--seed", action="store_true")
parser.add_argument("--origin", default="http://localhost:8080")
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--recovery", action="store_true")
mode.add_argument("--full-upload", action="store_true")
args = parser.parse_args()
compose = ["docker", "compose", "--env-file", args.env_file, "-p", args.project]
latencies = []
import_durations = []
ordinary_imports = []
peak_bytes = {}
stop_sampling = threading.Event()


def sample_memory():
    units = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}
    import re

    while not stop_sampling.is_set():
        result = subprocess.run(compose + ["ps", "-q"], capture_output=True, text=True)
        ids = result.stdout.split()
        if ids:
            result = subprocess.run(
                ["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}", *ids],
                capture_output=True,
                text=True,
            )
            for line in result.stdout.splitlines():
                match = re.match(r"(\S+) ([0-9.]+)([KMG]iB|B)", line)
                if match:
                    name, amount, unit = match.groups()
                    service = name.removeprefix(args.project + "-").rsplit("-", 1)[0]
                    peak_bytes[service] = max(
                        peak_bytes.get(service, 0), int(float(amount) * units[unit])
                    )
        stop_sampling.wait(2)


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
    started = time.monotonic()
    with urlopen(
        Request(
            args.origin + path,
            method=method,
            data=body,
            headers={"Origin": args.origin, **(headers or {})},
        ),
        timeout=30,
    ) as response:
        result = json.load(response)
        latencies.append(time.monotonic() - started)
        return result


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
    eventually(lambda: int(sql(query + " AND j.status='succeeded' AND j.attempts>1")) > 0)
    print("Redis worker recovery verified after lease expiry")


def restore_database(batch_id):
    service = run(compose + ["ps", "-q", "postgres"], capture_output=True, text=True).stdout.strip()
    image = run(
        ["docker", "inspect", "--format", "{{.Config.Image}}", service],
        capture_output=True,
        text=True,
    ).stdout.strip()
    instance = f"ilfa-a10-restore-{uuid4().hex}"
    query = (
        "SELECT version_num, (SELECT count(*) FROM visits), "
        "(SELECT count(*) FROM import_files "
        f"WHERE import_id='{batch_id}') FROM alembic_version"
    )
    expected = sql(query)
    with tempfile.TemporaryFile() as dump:
        run(
            compose + ["exec", "-T", "postgres", "pg_dump", "-U", "ilfa", "-Fc", "ilfa"],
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
                "--label",
                f"com.docker.compose.project={args.project}",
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
            assert expected == restored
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


def json_request(path, body=None, method="POST"):
    return request(
        path,
        method=method,
        body=json.dumps(body or {}).encode(),
        headers={"Content-Type": "application/json"},
    )


def campaign_flow():
    with tempfile.TemporaryDirectory(prefix="ilfa-synthetic-") as directory:
        image = run(
            [
                "docker",
                "inspect",
                "--format",
                "{{.Image}}",
                run(compose + ["ps", "-q", "api"], capture_output=True, text=True).stdout.strip(),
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
                f"{directory}:/output",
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
        files = sorted(Path(directory).glob("patient-*.xls"))
        for offset in range(0, len(files), 8):
            import_started = time.monotonic()
            _, path = accept_import(
                (file.name, file.read_bytes()) for file in files[offset : offset + 8]
            )
            eventually(lambda: request(path)["analytics_state"] == "ready")
            ordinary_imports.append(
                {
                    "files": len(files[offset : offset + 8]),
                    "seconds_until_snapshot": round(time.monotonic() - import_started, 2),
                }
            )
        patients = request("/api/v1/patients?segment_id=long_absent&limit=100")["items"]
        assert len(patients) == 25
        for patient in patients:
            json_request(
                f"/api/v1/patients/{patient['patient_id']}/messaging-consent",
                {"granted": True},
                "PUT",
            )
        campaign = json_request("/api/v1/campaigns", {"control_percent": 0, "window_days": 30})
        path = f"/api/v1/campaigns/{campaign['id']}"
        preview = json_request(path + "/preview")
        assert preview["assignments"]["treatment"] == 25
        # Consent revocation after approval must prevent submission.
        json_request(path + "/approve")
        revoked = patients[-1]["patient_id"]
        json_request(f"/api/v1/patients/{revoked}/messaging-consent", {"granted": False}, "PUT")
        run(compose + ["stop", "worker"], stdout=subprocess.DEVNULL)
        json_request(path + "/start")
        json_request(path + "/start")
        # Test fixture only: before any submission, choose three UUIDs whose residues
        # exercise the existing demo provider's delivered/failed/unknown paths.
        # Keep the job payload reference in the same transaction; no API/logic change.
        selected = sql(
            "SELECT id, job_id FROM messages "
            f"WHERE campaign_id='{campaign['id']}' AND patient_id!='{revoked}' ORDER BY id LIMIT 3"
        ).splitlines()
        assert len(selected) == 3
        for residue, record in enumerate(selected):
            old_id, job_id = record.split("|")
            candidate = uuid4().int
            new_id = str(UUID(int=candidate - candidate % 5 + residue))
            sql(
                "BEGIN; "
                f"UPDATE jobs SET payload=jsonb_build_object('message_id', '{new_id}') WHERE id='{job_id}'; "
                f"UPDATE messages SET id='{new_id}' WHERE id='{old_id}'; COMMIT"
            )
        run(compose + ["start", "worker"], stdout=subprocess.DEVNULL)

        def complete():
            messages = request(path + "/messages?limit=100")["items"]
            return (
                messages
                if len(messages) == 25 and all(m["status"] != "queued" for m in messages)
                else None
            )

        messages = eventually(complete)
        statuses = {m["status"] for m in messages}
        assert {"delivered", "failed", "unknown", "skipped"} <= statuses, statuses
        assert sql("SELECT count(*) FROM demo_submissions") == "24"
        unknown = next(m for m in messages if m["status"] == "unknown")
        event = {
            "provider_event_id": str(uuid4()),
            "message_id": unknown["id"],
            "status": "delivered",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
        }
        # Provider callbacks are intentionally hidden by frontend; use internal API.
        callback_code = (
            "import json,os; from urllib.request import Request,urlopen; "
            "event=" + repr(event) + "; "
            "req=Request('http://localhost:8000/api/v1/provider-events/demo',data=json.dumps(event).encode(),"
            "headers={'Content-Type':'application/json','Authorization':'Bearer '+os.environ['ILFA_DEMO_PROVIDER_TOKEN']}); "
            "print(json.load(urlopen(req))['applied'])"
        )
        first = run(
            compose + ["exec", "-T", "api", "python", "-c", callback_code],
            capture_output=True,
            text=True,
        ).stdout.strip()
        second = run(
            compose + ["exec", "-T", "api", "python", "-c", callback_code],
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert first == "True" and second == "False"
        late = event | {"provider_event_id": str(uuid4()), "status": "accepted"}
        run(
            compose
            + ["exec", "-T", "api", "python", "-c", callback_code.replace(repr(event), repr(late))],
            stdout=subprocess.DEVNULL,
        )
        assert (
            next(
                m
                for m in request(path + "/messages?limit=100")["items"]
                if m["id"] == unknown["id"]
            )["status"]
            == "delivered"
        )

        before = request(path + "/results")
        _, imported = accept_import([("return.xls", (Path(directory) / "return.xls").read_bytes())])
        eventually(lambda: request(imported)["analytics_state"] == "ready")
        after = request(path + "/results")
        # The returning A01 patient may be revoked, but remains in assigned treatment.
        assert after["treatment"]["visits"] == before["treatment"]["visits"] + 1
        assert (
            after["treatment"]["returned_patients"] == before["treatment"]["returned_patients"] + 1
        )
        # Redeliver already committed send jobs through real Redis Streams after restart.
        run(compose + ["stop", "worker"], stdout=subprocess.DEVNULL)
        jobs = sql("SELECT id FROM jobs WHERE type='message.send'").splitlines()
        for job in jobs:
            run(
                compose
                + [
                    "exec",
                    "-T",
                    "redis",
                    "redis-cli",
                    "XADD",
                    "ilfa:jobs",
                    "*",
                    "job_id",
                    job,
                    "type",
                    "message.send",
                ],
                stdout=subprocess.DEVNULL,
            )
        run(compose + ["start", "worker"], stdout=subprocess.DEVNULL)
        time.sleep(5)
        assert sql("SELECT count(*) FROM demo_submissions") == "24"
        assert len(request(path + "/messages?limit=100")["items"]) == 25
        assert request(f"/api/v1/messages/{unknown['id']}/events")["items"]
        print(
            "Campaign verified: consent, preview, approval, idempotent start/callback, all outcomes, second import and worker restart"
        )


def check_smoke():
    assert sql("SELECT count(*) FROM imports") == "0", "Use a fresh synthetic database"
    if args.recovery:
        run(compose + ["stop", "worker"], stdout=subprocess.DEVNULL)
    try:
        import_started = time.monotonic()
        names = ("normal.xls", "exact_duplicate.xls", "corrupted.xls")
        batch, path = accept_import((name, (FIXTURES / name).read_bytes()) for name in names)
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
        import_durations.append(round(time.monotonic() - import_started, 2))
        print("Compose smoke verified: auth, XLS, PostgreSQL, S3, Redis and dbt")
        if not args.seed:
            campaign_flow()
            restore_database(batch)
    finally:
        if args.recovery:
            run(compose + ["start", "worker"], stdout=subprocess.DEVNULL)


def seed_view():
    if request("/api/v1/imports")["total"] == 0:
        check_smoke()
    if request("/api/v1/campaigns"):
        return
    patients = request("/api/v1/patients?segment_id=long_absent")["items"]
    assert patients, "Seed requires a published synthetic segment"
    patient = patients[0]["patient_id"]
    json_request(f"/api/v1/patients/{patient}/messaging-consent", {"granted": True}, "PUT")
    campaign = json_request("/api/v1/campaigns", {"control_percent": 0, "window_days": 30})
    path = f"/api/v1/campaigns/{campaign['id']}"
    assert json_request(path + "/preview")["assignments"]["treatment"] >= 1
    json_request(path + "/approve")
    json_request(path + "/start")
    eventually(lambda: request(path)["status"] == "completed")
    print("Quick-view synthetic import, snapshot and demo campaign prepared")


started = time.monotonic()
sampler = threading.Thread(target=sample_memory, daemon=True)
sampler.start()
if args.seed:
    seed_view()
elif args.full_upload:
    check_full_upload()
else:
    check_smoke()


stop_sampling.set()
sampler.join(timeout=10)
report = {
    "elapsed_seconds": round(time.monotonic() - started, 2),
    "initial_import_seconds_including_recovery": import_durations,
    "ordinary_imports": ordinary_imports,
    "api_samples": len(latencies),
    "api_p95_seconds": round(
        sorted(latencies)[min(len(latencies) - 1, int(len(latencies) * 0.95))], 4
    ),
    "sampled_peak_container_bytes": peak_bytes,
    "memory_sample_interval_seconds": "2 + docker stats overhead",
    "synthetic_files": 8
    if args.full_upload
    else ((3 if import_durations else 0) if args.seed else 28),
    "load_acceptance_8652_files": False,
    "limitations": "Sequential small synthetic API requests, recovery included; sampled memory can miss short peaks; no concurrency or load acceptance.",
}
if not args.seed:
    destination = ROOT / "artifacts"
    destination.mkdir(exist_ok=True)
    (destination / "a10-api.json").write_text(json.dumps(report, indent=2) + "\n")
print(json.dumps(report))
