#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")/../.."
state=${ILFA_APP_STATE:-"${XDG_STATE_HOME:-$HOME/.local/state}/ilfa/app"}
project=${ILFA_APP_PROJECT:-ilfa-app}
case "$project" in
  ilfa-app|ilfa-app-*) ;;
  *) echo "Рабочий проект должен называться ilfa-app или ilfa-app-…" >&2; exit 64 ;;
esac
case "$state" in
  /*) ;;
  *) echo "ILFA_APP_STATE должен быть абсолютным путём" >&2; exit 64 ;;
esac
canonical_path() {
  python3 -c 'import sys; from pathlib import Path; print(Path(sys.argv[1]).resolve())' "$1"
}
state=$(canonical_path "$state")
case "$state/" in
  "$(pwd -P)/"*) echo "Храните рабочую конфигурацию вне Git" >&2; exit 64 ;;
esac
compose() (
  unset POSTGRES_PASSWORD DATABASE_URL AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY ILFA_PROXY_TOKEN
  unset ILFA_DEMO_PROVIDER_TOKEN GRAFANA_PASSWORD ILFA_PUBLIC_ORIGIN ILFA_HTTP_PORT
  unset ILFA_BACKEND_IMAGE ILFA_FRONTEND_IMAGE COMPOSE_PROFILES
  if [ -n "${ILFA_APP_PROFILE:-}" ]; then export COMPOSE_PROFILES="$ILFA_APP_PROFILE"; fi
  if [ -n "${ILFA_APP_TLS_CONFIG:-}" ]; then
    docker compose --env-file "$state/app.env" -p "$project" -f compose.yaml -f compose.app.yaml -f compose.app.tls.yaml "$@"
  else
    docker compose --env-file "$state/app.env" -p "$project" -f compose.yaml -f compose.app.yaml "$@"
  fi
)
initialize() {
  mkdir -p "$state"
  chmod 700 "$state"
  (set -C; printf '%s\n' "$project" > "$state/project") 2>/dev/null || true
  test "$(cat "$state/project")" = "$project"
  export ILFA_APP_BOOTSTRAP="$state/bootstrap"
  mkdir -p "$ILFA_APP_BOOTSTRAP" "$ILFA_APP_MODELS"
  chmod 700 "$ILFA_APP_BOOTSTRAP" "$ILFA_APP_MODELS"
  if [ ! -f "$state/app.env" ]; then
    port=${ILFA_APP_INITIAL_PORT:-8180}
    case "$port" in
      ''|0*|*[!0-9]*) echo "Укажите числовой порт ILFA_APP_INITIAL_PORT от 1 до 65535" >&2; exit 64 ;;
    esac
    if [ "${#port}" -gt 5 ] || [ "$port" -gt 65535 ]; then
      echo "Укажите порт ILFA_APP_INITIAL_PORT от 1 до 65535" >&2
      exit 64
    fi
    pending=$(mktemp -d "$state/.init.XXXXXX")
    trap 'rm -f "$pending/settings"; rmdir "$pending"' EXIT
    sh infra/bootstrap/local-env.sh "$pending/settings"
    sed "s|^ILFA_PUBLIC_ORIGIN=.*|ILFA_PUBLIC_ORIGIN=http://localhost:$port|" "$pending/settings" > "$pending/app.env"
    mv "$pending/app.env" "$pending/settings"
    printf '%s\n' "ILFA_HTTP_PORT=$port" 'ILFA_BACKEND_IMAGE=ilfa-app-backend:local' \
      'ILFA_FRONTEND_IMAGE=ilfa-app-frontend:local' >> "$pending/settings"
    if ! ln "$pending/settings" "$state/app.env"; then
      test -f "$state/app.env"
    fi
  fi
}
app_origin() {
  awk -F= '$1 == "ILFA_PUBLIC_ORIGIN" {print substr($0, index($0, "=") + 1)}' "$state/app.env"
}

start() {
  initialize
  compose up -d --build --wait --wait-timeout 240
  origin=$(app_origin)
  curl --fail --silent --show-error --retry 8 --retry-all-errors --max-time 5 \
    --output /dev/null "$origin/api/v1/session/mode"
  printf '%s\n' "$origin"
  if [ -f "$ILFA_APP_BOOTSTRAP/admin-password" ]; then
    printf 'Временный пароль admin хранится в %s/admin-password\n' "$ILFA_APP_BOOTSTRAP"
  fi
}
export ILFA_APP_BOOTSTRAP="$state/bootstrap"
export ILFA_APP_MODELS="$state/models" ILFA_APP_UID="$(id -u)" ILFA_APP_GID="$(id -g)"
if [ -f "$state/project" ] && [ "$(cat "$state/project")" != "$project" ]; then
  echo "Каталог состояния принадлежит другому Compose-проекту" >&2
  exit 64
fi
case "${1:-}" in
  start) start ;;
  compose) shift; test -f "$state/app.env"; compose "$@" ;;
  recover-admin)
    test -f "$state/app.env"
    compose stop frontend api
    compose run --rm --no-deps staff-init --recover
    start
    ;;
  backup)
    test -f "$state/app.env"
    destination=${2:?Укажите абсолютный путь новой копии}
    case "$destination" in /*) ;; *) exit 64 ;; esac
    destination=$(canonical_path "$destination")
    case "$destination/" in "$(pwd -P)/"*|"$state/"*) exit 64 ;; esac
    mkdir "$destination"
    compose stop frontend api worker s3
    compose up -d --wait postgres
    compose exec -T postgres pg_dump -U ilfa -d ilfa -Fc > "$destination/postgres.dump"
    docker run --rm --network none -v "${project}_s3:/source:ro" redis:7.4.8-alpine       tar -C /source -cf - . > "$destination/s3.tar"
    tar -C "$ILFA_APP_MODELS" -cf "$destination/models.tar" .
    python3 scripts/app/backup.py manifest "$destination"
    printf 'Резервная копия записана в %s. Кабинет остановлен.
' "$destination"
    ;;
  restore)
    source=${2:?Укажите путь к копии}
    case "$source" in /*) ;; *) exit 64 ;; esac
    python3 scripts/app/backup.py verify "$source"
    test "$project" != ilfa-app
    test ! -e "$state"
    test -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")"
    test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
    initialize
    compose create s3
    docker run --rm --network none -i -v "${project}_s3:/target" redis:7.4.8-alpine       tar -C /target -xf - < "$source/s3.tar"
    tar -C "$ILFA_APP_MODELS" -xf "$source/models.tar"
    compose up -d --wait postgres
    compose exec -T postgres pg_restore -U ilfa -d ilfa --exit-on-error --single-transaction       < "$source/postgres.dump"
    compose exec -T postgres psql -U ilfa -d ilfa -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
DO $restore$
BEGIN
    IF to_regclass('public.staff_sessions') IS NOT NULL THEN
        DELETE FROM staff_sessions;
    END IF;
END
$restore$;
UPDATE job_outbox SET published_at = NULL
WHERE job_id IN (SELECT id FROM jobs WHERE status = 'pending');
COMMIT;
SQL
    echo "Копия восстановлена. Проверьте адрес в app.env и запустите app-start."
    ;;
  status)
    if [ -f "$state/app.env" ]; then
      compose ps -a
      printf 'Рабочий кабинет %s — %s\n' "$project" "$(app_origin)"
    else
      echo "Рабочий кабинет не настроен"
    fi
    ;;
  stop) if [ -f "$state/app.env" ]; then compose stop; fi ;;
  toggle)
    if [ -f "$state/app.env" ] && [ -n "$(compose ps --status running -q frontend)" ]; then
      compose stop
    else
      start
    fi ;;
  *) exit 64 ;;
esac
