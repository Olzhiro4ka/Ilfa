"""Exercise the production stack on disposable synthetic-only projects."""

import json
import os
import socket
import subprocess
import tempfile
import time
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures/synthetic"
LOCAL = ["sh", "scripts/app/local.sh"]
API = "/api/v1"


class Cabinet:
    def __init__(self, origin):
        self.origin = origin
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))

    def call(self, path, method="GET", body=None, status=200, content_type="application/json"):
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
        request = Request(
            self.origin + API + path, method=method, data=body,
            headers={"Origin": self.origin, "Content-Type": content_type},
        )
        try:
            with self.opener.open(request, timeout=40) as response:
                assert response.status == status, (path, response.status)
                return json.load(response)
        except HTTPError as error:
            assert error.code == status, (path, error.code, error.read().decode())
            return None

    def login(self, login, password):
        return self.call("/session/login", "POST", {"login": login, "password": password})

    def setup(self, login, temporary, permanent):
        assert self.login(login, temporary)["password_change_required"]
        assert self.call("/session")["password_change_required"]
        self.call("/session/password", "POST", {"current_password": temporary, "password": permanent})
        assert not self.login(login, permanent)["password_change_required"]


def compose(env, *args):
    return subprocess.run(LOCAL + list(args), cwd=ROOT, env=env, check=True)


def scalar(env, sql):
    command = LOCAL + ["compose", "exec", "-T", "postgres", "psql", "-XAt",
                       "-v", "ON_ERROR_STOP=1", "-U", "ilfa", "-d", "ilfa", "-c", sql]
    return subprocess.check_output(command, cwd=ROOT, env=env, text=True).strip()


def await_ready(check, timeout=180):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if result := check():
            return result
        time.sleep(1)
    raise TimeoutError("Synthetic workflow timed out")


def upload(operator):
    batch = operator.call("/imports", "POST", status=201)["import_id"]
    path = f"/imports/{batch}"
    boundary = uuid4().hex
    body = bytearray()
    for name in ("normal.xls", "corrupted.xls"):
        body.extend((
            f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
            "Content-Type: application/vnd.ms-excel\r\n\r\n"
        ).encode())
        body.extend((FIXTURES / name).read_bytes() + b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode())
    operator.call(f"{path}/files", "POST", bytes(body), status=201,
                  content_type=f"multipart/form-data; boundary={boundary}")
    operator.call(f"{path}/finalize", "POST", status=202)
    await_ready(lambda: operator.call(path)["analytics_state"] == "ready")
    return batch


def scenario(root, env, restored):
    compose(env, "start")
    origin = f"http://localhost:{env['ILFA_APP_INITIAL_PORT']}"
    state = Path(env["ILFA_APP_STATE"])
    secret_file = state / "bootstrap/admin-password"
    assert secret_file.stat().st_mode & 0o777 == 0o600
    admin, operator, viewer = Cabinet(origin), Cabinet(origin), Cabinet(origin)
    password = "Synthetic-only-" + uuid4().hex
    admin.setup("admin", secret_file.read_text().strip(), password)
    assert not secret_file.exists()
    for client, role in ((operator, "operator"), (viewer, "viewer")):
        account = admin.call("/staff", "POST", {"login": role, "role": role}, status=201)
        client.setup(role, account["temporary_password"], password)
    employee = operator.call("/session")["employee_id"]
    admin.call("/session/demo-login", "POST", {"employee_id": "local-operator"}, status=404)
    batch = upload(operator)
    assert viewer.call(f"/imports/{batch}")["imported"] == 1
    viewer.call("/overview")
    viewer.call("/staff-audit", status=403)
    patient = operator.call("/patients")["items"][0]["patient_id"]
    operator.call(f"/patients/{patient}/messaging-consent", "PUT", {"granted": True})
    invitations = await_ready(lambda: operator.call("/invitations")["items"])
    task = invitations[0]
    assert task["booking_status"] == "unknown"
    outcome = operator.call(f"/invitations/{task['id']}/approve", "POST", {
        "revision": task["revision"],
    }, status=202)
    assert outcome["status"] == "approved"
    assert scalar(env, "SELECT count(*) FROM messages") == "0"
    assert scalar(env, "SELECT count(*) FROM jobs WHERE type = 'message.send'") == "0"

    journal = admin.call(f"/staff-audit?entity={batch}")
    assert any(entry["actor"] == employee and entry["action"] == "import.finalize" for entry in journal)
    assert any(entry["action"] == "analytics.complete" for entry in journal)
    admin.call(f"/staff/{employee}", "PATCH", {"role": "operator", "blocked": True})
    operator.call("/session", status=401)

    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    for seed in ("4107", "4108"):
        compose(env, "compose", "exec", "-T", "api", "python", "-m", "app.clinical_ml.model_store",
                "record-synthetic", "--seed", seed, "--revision", revision)
    second, first = [model["version"] for model in admin.call("/models")["versions"]]
    admin.call(f"/models/{first}/activate", "POST")
    admin.call(f"/models/{second}/activate", "POST")
    compose(env, "compose", "exec", "-T", "api", "python", "-m", "app.clinical_ml.evaluate",
            ".", second, "--cutoff", "2025-01-01", "--observed-until", "2025-12-31",
            "--synthetic-seed", "4110", "--compare-version", first)
    assert admin.call(f"/models/{second}/report")["status"] == "evaluated"
    admin.call(f"/models/{first}/rollback", "POST")
    compose(env, "stop")
    compose(env, "start")
    assert admin.call("/models")["active"] == first

    backup = root / "backup"
    compose(env, "backup", str(backup))
    compose(env, "stop")
    assert (backup / "manifest.json").is_file()
    compose(restored, "restore", str(backup))
    compose(restored, "start")
    admin = Cabinet(origin)
    admin.login("admin", password)
    assert admin.call(f"/imports/{batch}")["imported"] == 1
    after = admin.call(f"/staff-audit?entity={batch}")
    assert any(entry["actor"] == employee and entry["login"] == "operator" for entry in after)
    assert admin.call("/models")["active"] == first
    assert admin.call(f"/models/{second}/report")["status"] == "evaluated"
    object_key = scalar(restored, "SELECT object_key FROM import_files WHERE status = 'imported'")
    assert object_key
    compose(restored, "compose", "exec", "-T", "api", "python", "-c",
            "import asyncio,sys; from app.ingestion.storage import S3Storage; "
            "assert len(asyncio.run(S3Storage().get(sys.argv[1]))) > 0", object_key)
    print("A11: синтетический сценарий и восстановление пройдены")


def main():
    suffix = uuid4().hex[:10]
    with tempfile.TemporaryDirectory(prefix="ilfa-a11-") as folder:
        root = Path(folder)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        env = dict(
            os.environ,
            ILFA_APP_INITIAL_PORT=str(port),
            ILFA_APP_STATE=str(root / "source"),
            ILFA_APP_PROJECT=f"ilfa-app-ci-{suffix}",
        )
        restored = dict(env, ILFA_APP_STATE=str(root / "restored"),
                        ILFA_APP_PROJECT=f"ilfa-app-ci-restore-{suffix}")
        try:
            scenario(root, env, restored)
        finally:
            for project in (env, restored):
                if Path(project["ILFA_APP_STATE"], "app.env").exists():
                    subprocess.run(LOCAL + ["compose", "down", "--volumes"], cwd=ROOT, env=project)


if __name__ == "__main__":
    main()
