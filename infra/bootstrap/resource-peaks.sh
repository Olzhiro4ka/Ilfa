#!/usr/bin/env bash
# Pass a Compose project name and a duration in seconds. Redirect CSV outside Git.
set -euo pipefail
project=${1:?Compose project name}
duration=${2:-180}
deadline=$((SECONDS + duration))
echo 'epoch,container,cpu_percent,memory_used,memory_limit'
while ((SECONDS < deadline)); do
  # The set of containers changes during a cold startup.
  ids=$(docker ps --filter "label=com.docker.compose.project=$project" -q)
  if [[ -n "$ids" ]]; then
    mapfile_compat=()
    while IFS= read -r id; do mapfile_compat+=("$id"); done <<< "$ids"
    stamp=$(date +%s)
    if ! docker stats --no-stream --format '{{.Name}},{{.CPUPerc}},{{.MemUsage}}' "${mapfile_compat[@]}" 2>/dev/null |
      awk -v stamp="$stamp" -F ',| / ' 'NF == 4 {print stamp "," $1 "," $2 "," $3 "," $4}'; then
      # A container can disappear between listing it and collecting stats.
      sleep 1
    fi
  else
    sleep 1
  fi
done
