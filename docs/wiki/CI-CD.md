# CI и будущая доставка

[Оглавление](Home.md)

PR CI на GitHub-hosted runner: backend Ruff/pytest, OpenAPI, Alembic head и
миграции, PostgreSQL/Redis/dbt интеграция, frontend lint/typecheck/build и
сверка клиента, actionlint, скан истории на закрытые XLS/ключи и gitleaks.
pytest импорта использует Moto; реальный S3 проверяется отдельным `local-a10`
через Compose/SeaweedFS и production-сборку. `make smoke` выполняется без
Environment demo, SSH, DNS и Kubernetes. Временные проекты очищаются в finally
и always-step. Безопасные JSON/Playwright-отчёты загружаются отдельно от env и логов.

Actions закреплены SHA, permissions минимальны, lockfiles сохранены.
Агрегатор `required` требует fast, services и local-a10. Branch protection
не отключается; владельцу следует сохранить `required` обязательным для main.
Настройки защиты зависят от доступных возможностей приватного репозитория.

`release.yml` — независимая ручная публикация образов GHCR после того же CI
на main; digest выводится в summary. Автоматического deploy нет. Покупка VPS,
Environment demo и секреты стенда не являются требованиями текущего релиза.
Существующие environments/secrets/packages не удаляются.

Helm lint/template и манифестные проверки перенесены вместе с отложенным
K3s-путём согласно [ADR 0003](../adr/0003-local-first.md), бизнес-проверки сохранены.
Старый scripts/deploy-demo.sh сохранён: audit/self-test используются CI;
его удалённый deploy не вызывается. Публичный rollout/rollback не проверен.
Развёртывание на одном VPS отложено согласно [ADR 0003](../adr/0003-local-first.md).
