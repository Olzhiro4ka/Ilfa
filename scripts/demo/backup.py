#!/usr/bin/env python3
"""Offline backup of a local Compose database and its S3 files."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from local import compose, run

ARCHIVE_IMAGE = "postgres:16.13-bookworm"
PROJECT_NAME = re.compile(r"ilfa-(?:local|a10|restore)-[a-f0-9]{8,32}")
FILES = ("postgres.dump", "s3.tar")


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def archive_command(project, read_only):
    mount = f"type=volume,source={project}_s3,target=/store"
    if read_only:
        mount += ",readonly"
    return ["docker", "run", "--rm", "-i", "--network", "none", "--mount", mount, ARCHIVE_IMAGE]


def volume_names(project):
    return set(run(
        ["docker", "volume", "ls", "--filter", f"label=com.docker.compose.project={project}", "--format", "{{.Name}}"],
        capture_output=True, text=True,
    ).stdout.splitlines())


def schema_revision(command, env):
    return run(command + [
        "exec", "-T", "postgres", "psql", "-U", "ilfa", "-d", "ilfa",
        "-v", "ON_ERROR_STOP=1", "-XAtc", "SELECT version_num FROM alembic_version",
    ], env=env, capture_output=True, text=True).stdout.strip()


def backup(command, env, project, destination):
    available = volume_names(project)
    if not {f"{project}_postgres", f"{project}_s3"}.issubset(available):
        raise RuntimeError("PostgreSQL and S3 volumes must exist in the selected project.")
    active = set(run(
        command + ["ps", "--status", "running", "--services"], env=env, capture_output=True, text=True,
    ).stdout.splitlines())
    if active & {"frontend", "api", "worker", "s3", "redis", "migrate", "bucket"} or "postgres" not in active:
        raise RuntimeError("Stop the local Compose project and start only its postgres service before backup.")

    destination.mkdir(mode=0o700)
    with (destination / FILES[0]).open("wb") as stream:
        run(command + ["exec", "-T", "postgres", "pg_dump", "-Fc", "-U", "ilfa", "ilfa"], env=env, stdout=stream)
    with (destination / FILES[1]).open("wb") as stream:
        run(archive_command(project, True) + ["tar", "-C", "/store", "-cf", "-", "."], stdout=stream)
    (destination / "manifest.json").write_text(json.dumps({
        "format": 1, "project": project, "schema_revision": schema_revision(command, env),
        "sha256": {name: digest(destination / name) for name in FILES},
    }, indent=2) + "\n")


def restore(command, env, project, source):
    if not project.startswith("ilfa-restore-") or volume_names(project):
        raise RuntimeError("Restore requires a fresh ilfa-restore-<hex> project with no volumes.")
    ids = run(command + ["ps", "-aq"], env=env, capture_output=True, text=True).stdout.strip()
    if ids:
        raise RuntimeError("Restore project already has containers.")
    manifest = json.loads((source / "manifest.json").read_text())
    if manifest["format"] != 1 or any(manifest["sha256"][name] != digest(source / name) for name in FILES):
        raise RuntimeError("Backup format or SHA-256 verification failed.")
    run(command + ["create", "s3"], env=env)
    with (source / FILES[1]).open("rb") as stream:
        run(archive_command(project, False) + ["tar", "-C", "/store", "-xf", "-"], stdin=stream)
    run(command + ["up", "-d", "--wait", "postgres"], env=env)
    with (source / FILES[0]).open("rb") as stream:
        run(command + [
            "exec", "-T", "postgres", "pg_restore", "-U", "ilfa", "-d", "ilfa",
            "--no-owner", "--exit-on-error", "--single-transaction",
        ], env=env, stdin=stream)
    if schema_revision(command, env) != manifest["schema_revision"]:
        raise RuntimeError("Restored database revision differs from the backup manifest.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["backup", "restore"])
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if not PROJECT_NAME.fullmatch(args.project):
        parser.error("Specify the exact local demo or fresh restore Compose project.")
    os.umask(0o077)
    command, env = compose(args.env_file.resolve(), args.project)
    (backup if args.action == "backup" else restore)(command, env, args.project, args.directory.resolve())


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Backup operation failed: {error}") from None
