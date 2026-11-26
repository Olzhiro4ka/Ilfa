# Ильфа

«Ильфа» — веб-кабинет клиники. В нём можно импортировать XLS, анализировать
визиты и сегменты пациентов, управлять кампаниями и отслеживать доставку.

## Локальный запуск

Для локальной разработки и проверок используйте синтетические данные
и демо-провайдера сообщений.

Требования: Docker Desktop/Engine с Compose v2 и BuildKit, `make`, Python 3.10+
(стандартная библиотека), POSIX shell и OpenSSL. Первый запуск требует сети
для образов и зависимостей. Рекомендуется выделить Docker не менее 6 ГиБ RAM.

```sh
make demo
```

Первый запуск открывает кабинет для загрузки XLS. Для пустого стенда
`make demo-seed` явно добавляет синтетическую пачку.
`make demo-seed-invitations` добавляет пять учебных поводов для очереди на главной.
[Проверка приглашений](docs/wiki/A10-invitation-queue.md).

Откройте URL из вывода (обычно http://localhost:8080; если он уже занят —
http://localhost:8082). Сохранённый адрес: `make demo-status`.
Секреты и собственный Compose project находятся в `.demo/` с правами 700/600.
Повторный запуск сохраняет данные и секреты. На экране входа выберите
демонстрационного сотрудника или наблюдателя. Сообщения обрабатывает
демо-провайдер через локальный кабинет.

```sh
make demo-check  # изолированный сквозной сценарий с реальными сервисами
make demo-stop   # остановка с сохранением данных
make demo       # продолжение работы
make demo-reset  # удаление только своего демо после ввода имени проекта
```

Для demo-check дополнительно нужны uv и Node.js 24, `cd frontend &&
npm ci && npx playwright install chromium` (на Linux также системные зависимости
Chromium: `npx playwright install --with-deps chromium`). Для просмотра кабинета
Node, uv, PostgreSQL и Redis на хосте не требуются.

[Документация](docs/wiki/Home.md) · [Эксплуатация](docs/wiki/Operations.md) ·
[Сценарий локального показа](docs/wiki/Demo.md) ·
[Прогноз и приглашения A05](docs/wiki/Clinical-ML-Delivery.md) ·
[Решение local-first](docs/adr/0003-local-first.md)

Разработчикам: `make check`, `make test` требуют uv/Python 3.12.
`make smoke` вызывает тот же изолированный сценарий, что `make demo-check`.
Обычные pytest без TEST_DATABASE_URL пропускают сервисные проверки; Moto и
Playwright route-моки не считаются проверкой живых S3/API. Состав проверок и
фактические результаты указаны в [отчёте A10](docs/wiki/A10-report.md).

API `/api/v1`, OpenAPI в [docs/contracts/](docs/contracts/domain.md).
PostgreSQL хранит состояние и outbox, Redis передаёт ID заданий, S3 хранит XLS,
воркер импортирует и публикует проверенный dbt-срез, затем обрабатывает кампании.
[Архитектура и поток данных](docs/wiki/Architecture.md).
K3s/Helm и публичный CD отложены; текущий запуск не требует серверов или DNS.
