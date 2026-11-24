> Основной запуск: `make demo` из корня; [эксплуатация](../../docs/wiki/Operations.md).
> `make demo-check` управляет отдельным проектом и очисткой. Не используйте
> ручной smoke ниже поверх своего кабинета. K3s/Helm, VPS, ingress и связанные
> команды ниже — отложенный справочный путь, не критерии A10. [ADR 0003](../../docs/adr/0003-local-first.md).

# A07 · эксплуатация синтетического стенда

Compose и Helm используют один backend-образ. Команды образа `api`, `worker`,
`migrate`, `bucket`, `metrics` и `refresh --as-of-date YYYY-MM-DD` используют
одно окружение Python. В образ входят dbt-postgres и проект из A04. Воркеры
используют цикл A04 с обработчиками A02, A03 и A05. A06 собирается отдельно
и обслуживается Nginx на том же origin, что и `/api/v1/`.

## Чистая локальная машина

Нужны Docker с Compose v2 и BuildKit, Python 3 и OpenSSL. Запустите команды из корня
репозитория в новом Compose-проекте.

```sh
infra/bootstrap/local-env.sh /tmp/ilfa-a07.env
docker compose --env-file /tmp/ilfa-a07.env -p ilfa-a07 up -d --build --wait
python3 infra/bootstrap/compose-smoke.py --env-file /tmp/ilfa-a07.env --project ilfa-a07 --recovery
```

Кабинет открывается на http://localhost:8080. Локальный Nginx присваивает
роль operator и заменяет клиентские заголовки идентификации. Только loopback
получает опубликованные порты. Для метрик добавьте `--profile observability`
к `up`. Grafana на http://localhost:3000 требует пароль из локального
файла окружения. В Helm тот же профиль включается через
`observability.enabled=true`, Grafana доступна администратору через
`kubectl -n ilfa port-forward svc/grafana 3000:3000` и свой пароль.

Smoke использует три синтетические карточки, проверяет общий origin, S3,
очередь, публикацию витрины и восстановление PostgreSQL. С флагом
`--recovery` тест захватывает блокировку импорта, ждёт реального захвата
задания, останавливает воркер и проверяет повтор после истечения
120-секундной аренды. Для повторной проверки нужен отдельный пустой
Compose-проект. Остановите предыдущий проект, чтобы освободить loopback-порты.

Для холодного старта и полной загрузки запустите в отдельном терминале
`infra/bootstrap/resource-peaks.sh ilfa-a07 300 > /tmp/ilfa-a07-peaks.csv`
перед `up`. После readiness выполните тест полной загрузки, который передаёт
восемь синтетических XLS по 8 МиБ и ждёт публикации витрины.

```sh
python3 infra/bootstrap/compose-smoke.py --env-file /tmp/ilfa-a07.env --project ilfa-a07 --full-upload
```
 CSV содержит сэмплы CPU и памяти контейнеров. Приведите
единицы перед сравнением пиков, укажите объём пачки, длительность, архитектуру
и интервал сэмплирования. На VPS соберите отдельно `kubectl top pod --containers`
на том же сценарии и проверьте OOM/restarts и CPU throttling. Стартовые
requests и limits находятся в Helm values. RSS панели Grafana измеряет
процесс API, а сэмплы контейнера воркера включают дочерний dbt.

## Три K3s server на VPS

Подготовьте три Linux VPS с SSD, выделенной приватной сетью, уникальными
именами и синхронизацией часов. Смонтируйте SSD до запуска и добавьте
постоянную запись монтирования. Подготовьте приватный адрес Kubernetes API
для SAN. Для переключаемого API адрес должен балансировать TCP/6443 на
здоровые server. Принимающий адрес Kubernetes API и HTTPS-адрес кабинета
проверяются отдельно. Между приватными IP разрешите TCP 2379–2380, 6443 и
10250 и UDP 51820 для WireGuard. Закройте эти порты на публичных интерфейсах.
Проверьте правила хостового firewall и частной сети до подключения узлов.

На каждом сервере задайте `K3S_NODE_NAME`, `K3S_PRIVATE_IP`,
`K3S_PRIVATE_IFACE`, общий `K3S_API_ADDRESS` и путь `K3S_DATA_DIR` на SSD
(по умолчанию `/srv/ilfa-ssd/k3s`). Запишите токен из хранилища окружения
в root-only файл `/run/secrets/ilfa-k3s-token` или задайте другой
`K3S_TOKEN_FILE`. На первом узле выполните `k3s-server.sh init`. Для двух
остальных получите secure server token первого узла через защищённый канал
из `<data-dir>/server/token`, установите файл токена, задайте
`K3S_JOIN_ADDRESS` приватным IP первого узла и последовательно выполните
`k3s-server.sh join`. Проверьте `kubectl get nodes -o wide`, quorum etcd,
версию каждого server и `kubectl get --raw=/readyz` через приватный адрес
API. Автоматические резервные копии etcd создаются на SSD.

## Helm и маршруты

Выделите namespace `ilfa`. Из согласованного хранилища окружения создайте
Secret `ilfa-runtime` с ключами `POSTGRES_PASSWORD`, `DATABASE_URL`
(SQLAlchemy asyncpg, хост `postgres`), `AWS_ACCESS_KEY_ID`,
`AWS_SECRET_ACCESS_KEY`, `ILFA_PROXY_TOKEN` (32+ случайных символа hex),
`ILFA_DEMO_PROVIDER_TOKEN`, `ILFA_PUBLIC_ORIGIN` и `GRAFANA_PASSWORD`.
Для готового env-файла с ограниченными правами подходит
`kubectl -n ilfa create secret generic ilfa-runtime --from-env-file=<path>`.
Не записывайте этот файл в Git. Установите backend и frontend по digest
в `images.backend` и `images.frontend`. Их цели сборки определены в Compose.
Укажите SSD-узел в `storage.node` и установите chart с `--wait --wait-for-jobs`.
Миграционный Job работает перед готовностью Pod API. В совместимость
обновления входят применённые миграции, старые реплики и текущий воркер.
При изменении схемы согласуйте окно и при необходимости остановите воркер
перед Helm upgrade.

Публичный профиль требует `ingress.enabled=true`, host, существующий TLS
Secret и `ingress.authHost`. HTTPS-служба авторизации на `authHost` обслуживает
`GET /verify`: по cookie проверяет сессию сотрудника и группы, при успешном
доступе возвращает 2xx, `X-Ilfa-Role` и стабильный `X-Ilfa-User`, в остальных
случаях 401 или 403. Её выдача cookie и вход через IdP должны быть настроены
на origin кабинета в соответствии с ADR A00. Nginx проверяет TLS upstream,
перезаписывает заголовки и сам подставляет сервисный Bearer. Демо callback
провайдера доступен через прямой внутренний API при соответствующем доступе,
в UI используется подтверждение демо-доставки. Для локальной проверки
без Ingress установите `ILFA_PUBLIC_ORIGIN=http://localhost:8080` и
используйте `kubectl -n ilfa port-forward svc/frontend 8080:8080`.

Для устойчивого входа DNS кабинета ведёт на отказоустойчивый внешний
балансировщик. Он направляет TCP/443 на Traefik минимум двух доступных
VPS. Traefik направляет запросы во frontend, затем Nginx передаёт их в API. Настройте проверки на каждом backend и TLS SNI
для домена кабинета. Разрешите подключения к 443 только от внешнего
балансировщика, если он используется. Проверка внешнего переключения
последовательно отключает каждый ingress-узел и повторяет аутентифицированные
запросы через тот же DNS. Если DNS ведёт на единственный доступный публичный
адрес, потеря его узла лишает стенд входа. Потеря SSD-узла с PostgreSQL
лишает оба API readiness даже при доступном ingress. Локальное удаление
API Pod проверяет другое свойство, переключение внутри Service.

```sh
helm lint infra/helm/ilfa --set observability.enabled=true
helm template ilfa infra/helm/ilfa --set observability.enabled=true > /tmp/ilfa.yaml
kubeconform -strict -summary -kubernetes-version 1.34.5 /tmp/ilfa.yaml
uv run --project backend --locked python infra/bootstrap/check-manifests.py /tmp/ilfa.yaml
infra/bootstrap/check-replicas.sh ilfa http://localhost:8080
```

Prometheus собирает p95 по API-гистограмме без меток URL и пользователей.
Ошибка импорта считается по отклонённым файлам. Глубина и возраст очереди
считаются по активным заданиям PostgreSQL, повторы берутся из метрики A02.
В Helm Nginx и Prometheus обнаруживают готовые API-реплики через headless
Service. При штатной остановке API даёт endpoint время выйти из маршрутизации.
Backend и frontend имеют жёсткое правило размещения реплик по разным узлам.
Grafana и Prometheus не получают Ingress. Для доступа к namespace
ограничьте RBAC на port-forward и создание подов.

## Резервное копирование и восстановление

PostgreSQL, Redis и SeaweedFS имеют по одной реплике и отдельному
ReadWriteOnce PVC. Prometheus и Grafana также используют отдельные PVC.
Для локального `local-path` nodeSelector закрепляет Pod на SSD-узле,
а созданный PV привязан к узлу. План переноса закладывает новые PVC,
отдельное восстановление и переключение после проверки.

1. Для непротиворечивого копирования остановите вход новых записей и воркер.
   Выполните `kubectl -n ilfa exec postgres-0 -- pg_dump -U ilfa -Fc ilfa > ilfa.dump`.
   Сделайте копию объектов из `ilfa-imports` через аутентифицированный
   S3-клиент во внутренней сети. Сверьте список объектов и контрольные суммы
   и сохраните резервные копии в отдельном закрытом хранилище.
2. В тестовом namespace запустите отдельный пустой PostgreSQL той же
   версии с отдельным PVC и отдельный S3. Восстановите в пустую БД
   `kubectl -n ilfa-restore exec -i postgres-0 -- pg_restore --exit-on-error -U ilfa -d ilfa < ilfa.dump`.
   Восстановите объекты в тестовый bucket и сверяйте Alembic head, счётчики
   визитов и файлов, чтение файлов через API, результаты синтетического
   импорта. Перед запуском воркера проверьте состояния заданий и outbox.
   Redis с AOF можно восстановить с копии тома, сделанной при остановленном
   Redis. При восстановлении PostgreSQL в пустой Redis проверьте, что
   активные задания повторно опубликованы через A02 после аренды.
3. Для восстановления Grafana из резервной копии остановите экземпляр,
   сохраните его PVC и восстановите в отдельный PVC. Provisioning
   источника и дашборда берётся из чарта. Историю Prometheus копируйте
   отдельным снимком PVC при остановленном экземпляре.
4. Отдельно сохраните etcd через `sudo k3s etcd-snapshot save --name ilfa-manual`
   и перенесите снимок за пределы кластера. Secure server token храните
   отдельно от снимка. Проверьте восстановление на изолированном
   сервере той же версии с исходным токеном через
   `k3s server --cluster-reset --cluster-reset-restore-path=<snapshot>`,
   затем запустите сервер штатно и проверьте `/readyz` и Kubernetes
   Secrets. Снимок etcd включает объекты Kubernetes, данные PVC
   восстанавливаются из своих резервных копий.
