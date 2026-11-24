#!/usr/bin/env bash
set -euo pipefail

# Only the installed, owner-reviewed copy is an SSH command. Never execute a PR copy on demo.
valid_sha() { [[ $1 =~ ^[0-9a-f]{40}$ ]]; }
valid_image() { [[ $1 =~ ^ghcr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$ ]]; }
stage() {
  local operation=$1
  shift
  echo "Deployment stage: $operation" >&2
  "$operation" "$@"
}
transaction() {
  if stage migrate && stage upgrade && stage smoke && stage verify "$backend" "$frontend"; then
    return 0
  fi
  echo 'Deployment failed; restoring application revision (schema stays upgraded).' >&2
  rollback && smoke && verify "$old_backend" "$old_frontend" || {
    echo 'ROLLBACK FAILED: owner intervention required.' >&2
    return 2
  }
  echo 'Previous application digests verified.' >&2
  return 1
}

prepare_chart() {
  python3 - "$1" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1]) / 'templates/apps.yaml'
s = p.read_text()
marker = '---\napiVersion: batch/v1\nkind: Job\n'
assert s.count(marker) == 1, 'A07 init Job changed; review CD adapter'
p.write_text(s.split(marker)[0])
# Network policies for data services stay with the data release.
p = pathlib.Path(sys.argv[1]) / 'templates/network.yaml'
s = p.read_text()
import re
for name in ('postgres', 's3', 'redis', 'exporter', 'prometheus', 'grafana'):
    s, count = re.subn(r'\n  "' + name + r'" \(list[^\n]*\)', '', s)
    assert count == 1, 'A07 network rules changed; review CD adapter'
p.write_text(s)
PY

}

case "${1:-}" in
  audit)
    exec python3 - "${2:-HEAD}" <<'PY'
import pathlib, re, subprocess, sys

def forbidden(path, data):
    p = pathlib.PurePosixPath(path)
    synthetic = path.startswith('tests/fixtures/synthetic/')
    private = (p.suffix.lower() in {'.xls', '.xlsx', '.xlsm', '.dump', '.pem', '.key', '.p12'}
               and not (synthetic and p.suffix.lower() in {'.xls', '.xlsx', '.xlsm'}))
    private |= p.name == '.env' or p.name.startswith('.env.') and p.name != '.env.example'
    private |= any(x.lower() in {'private', 'private_xls', 'secrets', '.ssh'} for x in p.parts)
    patterns = [rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----',
                rb'gh[pousr]_[A-Za-z0-9]{36,}', rb'github_pat_[A-Za-z0-9_]{50,}',
                rb'AKIA[0-9A-Z]{16}', rb'xox[baprs]-[A-Za-z0-9-]{20,}']
    return private or any(re.search(pattern, data) for pattern in patterns)

if sys.argv[1] == '--test':
    assert forbidden('cards/input.xls', b'')
    assert not forbidden('tests/fixtures/synthetic/test.xls', b'fake')
    assert forbidden('tests/fixtures/synthetic/key.txt', b'gh' + b'p_' + b'a'*36)
    assert forbidden('.env.production', b'')
    assert not forbidden('.env.example', b'EXAMPLE=example')
    print('Data policy regressions passed')
    sys.exit()
# Scan each unique historical path/blob pair, including files deleted before the tip.
seen = set()
for commit in subprocess.check_output(['git', 'rev-list', sys.argv[1]], text=True).splitlines():
    for entry in subprocess.check_output(['git', 'ls-tree', '-rz', commit]).split(b'\0'):
        if not entry:
            continue
        meta, path = entry.split(b'\t', 1)
        mode, kind, oid = meta.split()
        if kind != b'blob' or (path, oid) in seen:
            continue
        seen.add((path, oid))
        data = subprocess.check_output(['git', 'cat-file', 'blob', oid.decode()])
        if forbidden(path.decode(), data):
            # Never print file contents, matching strings, or private filenames.
            sys.exit('Committed data/key policy failed; inspect the commit privately.')
print('All reachable committed paths and key signatures passed')
PY
    ;;
  self-test)
    bash "$0" audit --test
    valid_sha aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
    ! valid_sha 'main; echo unsafe'
    valid_image "ghcr.io/test/backend@sha256:$(printf '%064d' 0)"
    ! valid_image ghcr.io/test/backend:latest
    backend=new-backend frontend=new-frontend old_backend=old-backend old_frontend=old-frontend
    events=$(mktemp)
    trap 'rm -f "$events"' EXIT
    migrate() { echo migrate >> "$events"; }
    upgrade() { echo upgrade >> "$events"; }
    smoke() { echo smoke >> "$events"; }
    verify() { echo "verify $1 $2" >> "$events"; }
    rollback() { echo rollback >> "$events"; }
    transaction
    test "$(cat "$events")" = $'migrate\nupgrade\nsmoke\nverify new-backend new-frontend'
    : > "$events"
    upgrade() { echo upgrade >> "$events"; return 1; }
    if transaction; then exit 1; else test "$?" = 1; fi
    test "$(cat "$events")" = $'migrate\nupgrade\nrollback\nsmoke\nverify old-backend old-frontend'
    : > "$events"
    upgrade() { echo upgrade >> "$events"; }
    smoke() { echo smoke >> "$events"; test "$(wc -l < "$events" | tr -d ' ')" -gt 3; }
    if transaction; then exit 1; else test "$?" = 1; fi
    test "$(cat "$events")" = $'migrate\nupgrade\nsmoke\nrollback\nsmoke\nverify old-backend old-frontend'
    smoke() { return 0; }
    upgrade() { return 1; }
    rollback() { return 1; }
    if transaction; then exit 1; else test "$?" = 2; fi
    chart_test=$(mktemp -d)
    cp -R infra/helm/ilfa/. "$chart_test/"
    prepare_chart "$chart_test"
    ! grep -q 'kind: Job' "$chart_test/templates/apps.yaml"
    ! grep -q '"postgres" (list' "$chart_test/templates/network.yaml"
    rm -rf "$chart_test"
    echo 'Deployment transaction and chart adapter regressions passed (command doubles, not a cluster test)' 
    ;;
  deploy)
    test "$#" = 4
    commit=$2 backend=$3 frontend=$4
    if ! valid_sha "$commit" || ! valid_image "$backend" || ! valid_image "$frontend"; then
      echo 'Invalid commit or digest reference.' >&2
      exit 2
    fi
    for component in backend frontend; do
      image=$backend
      if [[ $component = frontend ]]; then image=$frontend; fi
      [[ $image == "ghcr.io/olzhiro4ka/ilfa/$component@sha256:"* ]]
      published=$(skopeo inspect --authfile /etc/ilfa/ghcr-read.json --format '{{.Digest}}' "docker://ghcr.io/olzhiro4ka/ilfa/$component:$commit")
      test "$published" = "${image##*@}"
      revision=$(skopeo inspect --authfile /etc/ilfa/ghcr-read.json --format '{{index .Labels "org.opencontainers.image.revision"}}' "docker://$image")
      test "$revision" = "$commit"
    done
    # Host-owned constants and files; credentials never come from the repository.
    export KUBECONFIG=/etc/ilfa/demo.kubeconfig
    namespace=demo release=ilfa-app
    exec 9>/var/lock/ilfa-demo.lock
    flock -x -w 300 9
    test "$(helm version --template '{{.Version}}')" = v3.17.3
    cd /opt/ilfa/repository
    git fetch origin main --tags --quiet
    git merge-base --is-ancestor "$commit" origin/main
    chart_root=$(mktemp -d)
    chart=$chart_root
    trap 'rm -rf "$chart_root"' EXIT
    git archive "$commit" infra/helm/ilfa | tar -x -C "$chart"
    chart=$chart/infra/helm/ilfa
    # A07 data and monitoring resources belong to their independently managed release.
    rm "$chart/templates/data.yaml" "$chart/templates/monitoring.yaml"
    prepare_chart "$chart"
    previous=$(helm history "$release" -n "$namespace" -o json | python3 -c 'import json,sys; h=json.load(sys.stdin); print(max(x["revision"] for x in h if x["status"] == "deployed"))')
    read -r old_backend old_frontend < <(helm get values "$release" -n "$namespace" -o json | python3 -c 'import json,sys; v=json.load(sys.stdin); print(v["images"]["backend"],v["images"]["frontend"])')
    valid_image "$old_backend" && valid_image "$old_frontend"
    migrate() {
      # Serialization covers migrations, rollout, smoke and rollback. Namespace role only.
      kubectl -n "$namespace" delete job ilfa-cd-migrate --ignore-not-found >/dev/null || return
      kubectl -n "$namespace" create job ilfa-cd-migrate --image="$backend" --dry-run=client -o json |
        python3 -c 'import json,sys; j=json.load(sys.stdin); p=j["spec"]["template"]["spec"]; p["restartPolicy"]="Never"; p["imagePullSecrets"]=[{"name":"ghcr-read"}]; c=p["containers"][0]; c["args"]=["migrate"]; c["envFrom"]=[{"secretRef":{"name":"ilfa-runtime"}}]; j["spec"]["backoffLimit"]=0; j["spec"]["activeDeadlineSeconds"]=600; print(json.dumps(j))' |
        kubectl -n "$namespace" apply -f - >/dev/null || return
      kubectl -n "$namespace" wait --for=condition=complete job/ilfa-cd-migrate --timeout=610s
    }
    upgrade() {
      helm upgrade "$release" "$chart" -n "$namespace" -f /etc/ilfa/demo-values.yaml \
        --set-string "images.backend=$backend" --set-string "images.frontend=$frontend" \
        --wait --wait-for-jobs --timeout 10m --history-max 10
    }
    smoke() {
      local url
      url=$(cat /etc/ilfa/demo-url)
      [[ $url == https://* ]] || return
      curl --config /etc/ilfa/demo-curl.conf --fail --silent --show-error --max-time 30 "$url/" -o /dev/null || return
      curl --config /etc/ilfa/demo-curl.conf --fail --silent --show-error --max-time 30 "$url/api/v1/session" |
        python3 -c 'import json,sys; assert json.load(sys.stdin)["role"] in ("operator", "admin", "viewer")' 
    }
    verify() {
      local name expected actual
      for name in api worker frontend; do
        expected=$1
        if [[ $name = frontend ]]; then expected=$2; fi
        kubectl -n "$namespace" rollout status "deployment/$name" --timeout=180s || return
        actual=$(kubectl -n "$namespace" get "deployment/$name" -o jsonpath='{.spec.template.spec.containers[0].image}') || return
        test "$actual" = "$expected" || return
      done
    }
    rollback() { helm rollback "$release" "$previous" -n "$namespace" --wait --wait-for-jobs --timeout 10m; }
    transaction
    printf 'Demo updated: commit %s\nBackend %s\nFrontend %s\n' "$commit" "$backend" "$frontend"
    ;;
  *) echo 'Usage: deploy-demo.sh audit [ref] | self-test | deploy COMMIT BACKEND@DIGEST FRONTEND@DIGEST' >&2; exit 2 ;;
esac
