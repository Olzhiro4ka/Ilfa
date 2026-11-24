# CI/CD · A08

[Оглавление](Home.md)

Страница читается прямо в приватном репозитории. Отдельная GitHub Wiki и её публикация не используются.
Зависимости: A00 (Makefile, OpenAPI, uv.lock), A01 (только синтетические XLS),
A02–A05 (интеграционные тесты), A06 (package-lock.json, кабинет), A07 (Compose,
Dockerfile, Helm, HTTP smoke). Полный сценарий кампании и браузерная приёмка — A10.
Продуктовые контракты и миграции A08 не изменяет.

## Проверки PR

`CI / fast` и `CI / services` работают на GitHub-hosted Ubuntu 24.04. Ни один
не получает Environment demo, SSH-ключ или доступ к кластеру. `contents: read`
задан на workflow; checkout не сохраняет токен. `pull_request_target` не используется.
Владелец должен сделать **CI / required** обязательной проверкой main, включить
ревью PR и запретить обход защиты. Агрегатор падает при failure, cancelled или skipped
любой зависимости. Проверка fork выполняется на PR merge commit, сканер также читает
историю PR head. Недоверенные workflows нельзя принимать без ревью.

Быстрый job: Ruff, OpenAPI, один Alembic head, foundation pytest, frontend
`npm ci`, lint/typecheck/build и сверка генерируемых типов. Проверяются actionlint
1.7.7, Helm 3.17.3 lint/template и инварианты readiness A07. Все actions закреплены
полным SHA. Python и JS устанавливаются из закоммиченных uv.lock/package-lock.json;
изменения зависимостей требуют обновления соответствующего lockfile.

Сканер `deploy-demo.sh audit` проверяет все уникальные пары путь/blob во всей
достижимой истории, включая удалённые файлы. Запрещены XLS/XLSX/XLSM вне
`tests/fixtures/synthetic/`, дампы, файлы ключей, приватные каталоги и env-файлы
кроме `.env.example`. Исключение синтетических XLS не отключает поиск ключей.
Gitleaks 8.24.3 дополнительно проверяет историю без allowlist и без вывода
совпадений в Actions. Сканеры не определяют происхождение произвольного текста:
ревью происхождения новых данных остаётся обязательным. Нельзя добавлять
закрытую карточку, чтобы проверить блокировку: используйте искусственный файл.
При утечке ключ отзывается, история очищается по отдельной процедуре владельца.

Сервисный job применяет миграции на пустом PostgreSQL 16.13, включает все
PostgreSQL/Redis-интеграции через переменные TEST_DATABASE_URL/TEST_REDIS_URL,
запускает pytest с analytics group. A04 выполняет реальные `dbt build` в
изолированных схемах. S3 в pytest A03 — Moto, **не проверка реального S3**.
Поэтому отдельный чистый Compose-проект с SeaweedFS запускает HTTP smoke A07:
UI, авторизация, импорт синтетических XLS, PostgreSQL, Redis, S3 и dbt.
Тома удаляются в always-step. `make smoke` пока является только TestClient-проверкой
A00; полную приёмку A10 он не заменяет. Логи контейнеров не загружаются как
артефакты, секретные env-файлы удаляются. Регрессии deploy-транзакции используют
подменённые команды и не считаются испытанием Kubernetes.

## Публикация образов

`Release demo` запускает тот же CI через workflow_call. Только успешный push
main или тег `v*`, чей commit принадлежит истории main, допускает job publish.
Только этот job имеет `packages: write`. GHCR-пути:
`ghcr.io/olzhiro4ka/ilfa/backend:<commit>` и `frontend:<commit>`.
Оба образа имеют OCI label `org.opencontainers.image.revision`; digest и commit
публикуются в Actions summary. Развёртывание использует только `@sha256:…`.
Тег публикует образы; автоматическое обновление demo происходит только после main.
CI для push запускается и отдельно для branch protection, и внутри release.

Ручной redeploy: выберите workflow на **main**, укажите полный source commit,
backend и frontend с digest из предыдущего summary. Проверяется успешный push-run
CI этого commit; на узле проверяются совпадение digest с SHA-тегом и OCI revision
обоих образов. SHA-теги нельзя удалять или перезаписывать другим publisher.
Пара от разных commit, latest-тег, commit вне main или неподходящий GHCR-путь
отклоняются. Неудачный deploy не препятствует повтору ранее проверенных образов.

## Подготовка владельцем доступа demo

На момент подготовки A08 GitHub Environment отсутствовал; работающий SSH-доступ,
DNS, RBAC и адрес стенда не предоставлены. Workflow не создаёт инфраструктуру.
До слияния и включения CD владелец выполняет следующие действия.

1. Создаёт Environment **demo**, разрешает только ветку main, при необходимости
   назначает reviewers. Добавляет secrets `DEMO_SSH_HOST`, `DEMO_SSH_USER`,
   `DEMO_SSH_KEY`, `DEMO_KNOWN_HOSTS` и Environment variable `DEMO_URL` (HTTPS).
   known_hosts получает и сверяет по независимому каналу с консолью узла.
   Pipeline не делает ssh-keyscan и не отключает StrictHostKeyChecking.
2. Устанавливает на узле управления Helm **v3.17.3**, kubectl, Python 3, curl,
   skopeo, git, tar, flock. Устанавливает проверенную копию `deploy-demo.sh`
   как `/usr/local/sbin/ilfa-deploy-demo`, root-owned, недоступную deploy-пользователю
   для записи. Скрипт из загруженного commit не исполняется.
3. Создаёт `/opt/ilfa/repository` с origin этого репозитория; доступ на fetch —
   read-only. Создаёт `/etc/ilfa/demo.kubeconfig` с RBAC только namespace **demo**.
   Разрешает чтение workloads/pods/events, управление объектами приложения,
   migration Jobs и Helm release Secrets. Нет cluster-admin, namespaces/CRDs/nodes,
   доступа к другим namespace. Эти права позволяют запускать код приложения в demo;
   namespace не должен содержать production-секретов.
4. Создаёт writable для deploy-пользователя `/var/lock/ilfa-demo.lock`, файл
   `/etc/ilfa/demo-values.yaml` (ingress, imagePullSecrets, existingSecret, ресурсы),
   `/etc/ilfa/demo-url` и root-managed `/etc/ilfa/demo-curl.conf` с проверяемым TLS
   и короткоживущей cookie синтетического пользователя для HTTP UI/API smoke.
   Не использовать insecure, location-trusted или вывод HTTP-тел. Smoke проверяет
   UI `/`, JSON `/api/v1/session`; readiness проверяется probes и rollout.
5. Настраивает read-only GHCR authfile `/etc/ilfa/ghcr-read.json` для skopeo и
   Kubernetes imagePullSecret **ghcr-read** для migration Job и workloads.
   Приватный GHCR без credentials кластера не заработает. Секреты runtime
   **ilfa-runtime** и S3 bucket подготовлены заранее по A07.
6. Назначает SSH-ключу forced command без PTY/forwarding, отдельного shell-доступа
   или sudo. Пример root-owned wrapper `/usr/local/sbin/ilfa-demo-ssh`:

```bash
#!/usr/bin/env bash
set -euo pipefail
read -r command commit backend frontend extra <<< "${SSH_ORIGINAL_COMMAND:-}"
[[ $command = deploy && -z ${extra:-} ]]
[[ $commit =~ ^[0-9a-f]{40}$ ]]
[[ $backend =~ ^ghcr\.io/olzhiro4ka/ilfa/backend@sha256:[0-9a-f]{64}$ ]]
[[ $frontend =~ ^ghcr\.io/olzhiro4ka/ilfa/frontend@sha256:[0-9a-f]{64}$ ]]
exec /usr/local/sbin/ilfa-deploy-demo deploy "$commit" "$backend" "$frontend"
```

В authorized_keys: `restrict,command="/usr/local/sbin/ilfa-demo-ssh"` перед ключом.
Рабочие файлы и credentials не должны быть доступны для изменения через этот ключ.
Проверить отклонение произвольной команды, shell-метасимволов и port-forward.

Если узел доступен только в приватной сети, владелец организует исходящий
защищённый туннель/overlay либо проверенный bastion с отдельными known_hosts,
узкими ACL и краткоживущим доступом доверенного deploy job. Это отдельная настройка:
текущий workflow предполагает достижимый SSH endpoint и fail-closed без него.
Публичные PR не подключаются к такому runner или туннелю.

## Отдельный жизненный цикл хранилищ

Chart A07 пока включает приложение, PostgreSQL/S3/Redis и мониторинг. CD извлекает
из выбранного commit копию chart, удаляет data/monitoring templates и init Job,
оставляет политики сети только приложения. Миграции выполняются отдельным Job
**до** обновления Pods. Проверки структуры шаблонов падают при несовместимом
изменении A07: обновление адаптера требует ревью. Исходный chart A07 не меняется.

Релиз **ilfa-app** должен существовать с предыдущими backend/frontend digest,
сохранёнными в Helm values. Первичная установка и разделение ранее общего релиза
проводятся владельцем отдельно: сохранить backup, согласовать владение объектами,
установить независимый data-release, подготовить bucket и runtime Secret, затем
установить application-only chart с тем же адаптером. Нельзя автоматически
передавать Helm-владение или удалять PVC. Эта процедура и независимый data-chart
требуют согласования с A07 до первого CD. Скрипт не имеет `--install` и при
отсутствии предыдущей версии останавливается до миграций.

## Порядок обновления и отката

GitHub concurrency `demo-deployment` не отменяет уже запущенное обновление;
flock на узле сериализует миграции, rollout, smoke и rollback, включая ручной SSH.
GitHub может заменить ожидающий pending-run более новым; активный run сохраняется.
Job миграции ограничен 600 секундами, Helm 3.17.3 использует `--wait
--wait-for-jobs --timeout 10m`, затем проверяются readiness и HTTP UI/API.
Actions summary и GitHub Deployment связывают URL, commit и два digest.

Любая ошибка транзакции пишет название неуспешного этапа, выполняет `helm rollback`
на последнюю deployed-ревизию, повторяет HTTP smoke и сверяет backend/worker/frontend
с прежними digest после rollout. Неуспешный новый релиз остаётся красным даже при
успешном откате. Ошибка отката требует вмешательства владельца. БД не делает
`alembic downgrade`. Миграции должны поддерживать старые API/worker. Необратимые
изменения запрещены в обычном CD: отдельное окно, проверка бэкапа и репетиция
восстановления. Потеря узла, SSH или принудительное убийство процесса могут
потребовать ручного восстановления; health и digest проверяются перед повтором.

## Приёмка перед включением автоматического CD

- Искусственный плохой PR: Ruff/OpenAPI, synthetic-policy, actionlint или тест
  делают CI / required красным; тест fork не имеет Environment и packages:write.
- Push main: зелёный CI → два GHCR digest → demo Deployment с URL и source SHA.
- Manual redeploy: прежняя проверенная пара digest; неправильный SHA/digest отклонён.
- В синтетическом demo отдельно испытать образ с ошибкой readiness или HTTP smoke:
  job красный, `helm history` показывает восстановление прежней ревизии, оба прежних
  digest и HTTP smoke подтверждены, схема БД остаётся на новой совместимой ревизии.

Эти живые GitHub/GHCR/SSH/Kubernetes испытания нельзя считать выполненными по
локальным unit-регрессиям. Полный браузерный и кампанийный smoke ожидает A10.
