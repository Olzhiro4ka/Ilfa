#!/usr/bin/env bash
# Target an isolated acceptance namespace using the active kubeconfig context.
set -euo pipefail
namespace=${1:?namespace required}
origin=${2:?running port-forward URL or authenticated test origin required}
k=(kubectl -n "$namespace")

"${k[@]}" rollout status deployment/api --timeout=180s
pods=$("${k[@]}" get pod -l ilfa-component=api -o json)
jq -e '
  [.items[] | select(.metadata.deletionTimestamp == null)
   | select(any(.status.conditions[]; .type == "Ready" and .status == "True"))
   | .spec.nodeName] | unique | length == 2
' <<< "$pods" >/dev/null
victim=$(jq -r '.items[] | select(.metadata.deletionTimestamp == null) | .metadata.name' <<< "$pods" | head -1)
ready_endpoints() {
  "${k[@]}" get endpointslice -l kubernetes.io/service-name=api -o json |
    jq -r '[.items[].endpoints[] | select(.conditions.ready) | .targetRef.name] | .[]'
}
ready_endpoints | grep -Fx "$victim" >/dev/null
curl -fsS "$origin/api/v1/session" >/dev/null
"${k[@]}" delete pod "$victim" --wait=false
for ((sample=0; sample<15; sample++)); do
  curl -fsS --max-time 5 "$origin/api/v1/session" >/dev/null
  sleep 1
done
"${k[@]}" rollout status deployment/api --timeout=180s
endpoints=$(ready_endpoints)
if grep -Fxq "$victim" <<< "$endpoints"; then
  echo "Deleted API pod is still in ready endpoints" >&2
  exit 1
fi
[[ $(wc -l <<< "$endpoints") -eq 2 ]]
"${k[@]}" get pods -l ilfa-component=api -o wide
