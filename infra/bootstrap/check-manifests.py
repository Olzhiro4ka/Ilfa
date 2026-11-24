#!/usr/bin/env python3
"""Check that rendered Helm readiness probes match Compose."""

from pathlib import Path
from sys import argv

import yaml

ROOT = Path(__file__).resolve().parents[2]
compose = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]
workloads = {
    item["metadata"]["name"]: item["spec"]["template"]["spec"]["containers"][0]
    for item in yaml.safe_load_all(Path(argv[1]).read_text())
    if item and item["kind"] in ("Deployment", "StatefulSet")
}

for name in ("postgres", "redis", "s3"):
    compose_probe = compose[name]["healthcheck"]["test"]
    assert compose_probe[0] == "CMD", name
    assert workloads[name]["readinessProbe"]["exec"]["command"] == compose_probe[1:], name
    assert workloads[name]["livenessProbe"]["exec"]["command"] == compose_probe[1:], name

for name in ("api", "frontend"):
    probe = workloads[name]["readinessProbe"]["httpGet"]
    assert probe["path"] == "/health/ready", name
    endpoint = f":{probe['port']}{probe['path']}"
    assert any(endpoint in argument for argument in compose[name]["healthcheck"]["test"]), name
    assert workloads[name]["livenessProbe"]["httpGet"]["path"] == "/health/live", name

print("Health probe parity verified for five services")
