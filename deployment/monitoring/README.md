# Мониторинг установки

Отдельный Compose-проект добавляет Grafana OSS и Prometheus TSDB к уже установленному
порталу. Он не пересоздает портал, агента или стенды. Портал и задания продолжают
работать при выключенном мониторинге. Исходники находятся здесь, адреса, секреты,
настройки установки и данные - за пределами checkout.

В [составе выпуска](../../versions.json) этот комплект имеет отдельный ключ
`monitoring` и отображается в портале строкой «Мониторинг». Модуль включает
Compose-конфигурации, шлюз сводных метрик, панели Grafana и сбор данных в
`stands/monitoring.py`. Версия модуля относится к коду в составе выпуска;
состояние отдельно запущенных служб она не подтверждает. Подключение сборщика
к worker учитывается также в версии `stands`, а API и интерфейс - в версиях
`portal-api` и `portal-ui`.

Если в установке уже работает роль [observability](../../observability/README.md),
используйте вариант с общей TSDB ниже. Основной `compose.yaml` предназначен для
установки, где Prometheus еще нет. Одновременно оба варианта запускать не нужно.

## Состав и граница доступа

```text
Браузер -> Grafana Overview (анонимный Viewer, организация 1)
             -> aggregate-gateway -> приватный Prometheus -> API портала
                                                        -> Linux exporters (опция)
Оператор -> Grafana Details (отдельный вход, опциональный профиль details)
             -> приватный Prometheus
```

У общей Grafana единственный неизменяемый источник `portal-overview-source`, адрес
`aggregate-gateway:8080`. Сети Docker отделяют ее от Prometheus и закрытой Grafana.
Gateway принимает только одиночные селекторы разрешенных gauges, с необязательным
фильтром `host="..."` или `host=~"..."`. Произвольный PromQL, дополнительные метки,
контейнерные метрики, `up`, `scrape_*`, `targets`, `rules`, federation и операции
записи не проходят. Gateway удаляет из результатов все метки кроме `__name__` и
`host`, ограничивает discovery имен, меток, series и metadata. Ошибки TSDB наружу
не передаются. Константы `1` и `1+1` для проверки источника Grafana вычисляются локально.

Во всех upstream-запросах gateway принудительно добавляет
`job="portal-infrastructure"`, включая запросы имен хостов и series. Пользователь
не может заменить этот фильтр. Дополнительно ответы query/series проверяются на
тот же job перед удалением приватных меток. Совпадающие имена gauges, принятые от
других scrape jobs или приемников нагрузки, не попадают в общий просмотр.

Это серверная граница доступа, независимая от панелей и скрытия кнопок Grafana.
Viewer может изменять запросы через API источника, но получает те же разрешенные
агрегаты. Prometheus, gateway и exporters не публикуют порты на хост.
Отдельный публичный Prometheus здесь не нужен: у него сохранялись бы автоматически
созданные `up` и `scrape_*` с внутренними `job`/`instance`.

Приватная Grafana живет в другом контейнере и томе. Ее организация 1 не связана с
организацией 1 общей Grafana. Анонимный доступ выключен; пароль и ключ шифрования
отдельные. Там доступны детали контейнеров, будущих прогонов и Linux exporters.
Этот вход дает данные всей установки: выдавайте его только операторам всей
инфраструктуры. Разграничение деталей по правам проектов портала здесь не реализовано.
Не добавляйте приватный источник в общую Grafana.

## Подготовка существующей установки

Сначала включите [сбор снимков на хосте](../../docs/local-stand-agent.md#мониторинг-сервера-и-docker).
В окружении API укажите `PORTAL_GRAFANA_URL`, равный адресу браузера из
`--grafana-url`. Доступ к подробностям каждого контейнера остается закрытым.

Нужны Python 3.12+ и Docker Compose. Все команды выполняются из этого каталога.
Пример для Windows; адреса замените адресами своей установки:

```powershell
python configure.py --directory S:/portal-install/monitoring --portal-url http://host.docker.internal:18080 --portal-origin http://localhost:18080 --grafana-url http://localhost:13000
docker compose --env-file S:/portal-install/monitoring/.env config --quiet
```

Пример для Linux/macOS:

```sh
python3 configure.py --directory /opt/portal-install/monitoring --portal-url http://host.docker.internal:18080 --portal-origin https://portal.example --grafana-url https://charts.example
docker compose --env-file /opt/portal-install/monitoring/.env config --quiet
```

`--portal-url` - адрес backend, доступный **из контейнера**, с необязательным
базовым путем. `localhost` внутри контейнера указывает на сам контейнер.
`host.docker.internal` включен через `host-gateway`; на Linux сервис портала должен
слушать адрес, доступный с Docker bridge. Если портал подключен только к отдельной
Docker-сети, добавьте Prometheus в эту сеть своим Compose override и используйте
DNS-имя backend через готовый overlay, описанный ниже. Для HTTPS используется обычная проверка сертификата. Частный CA
подключается своим read-only mount и `tls_config.ca_file` в `prometheus.yaml`.

`--portal-origin` - точный origin браузера без пути: схема, имя и порт. Он задает
CSP `frame-ancestors`; встроить общие панели может этот origin и сама Grafana.
У портала его собственная CSP должна разрешать адрес Grafana в `frame-src`.
`--grafana-url` - адрес Grafana для браузера, допускает путь вроде `/grafana`.
Для HTTPS настройте reverse proxy и передачу исходного Host и X-Forwarded-Proto.
Оба браузерных адреса должны использовать HTTPS, если портал открыт по HTTPS.

Скрипт создаст `.env`, `prometheus.yaml`, `grafana.ini`, пустой `exporters.json`
и каталог `secrets`. Новые пароли и токены генерируются случайно. Повтор сохраняет
существующие секреты и список exporters, обновляет остальные настройки. Чтобы
использовать уже настроенный токен, передайте `--token-file <файл>`.

1. Задайте backend `PORTAL_METRICS_TOKEN` содержимым `secrets/portal_metrics_token`.
   Не передавайте его frontend. Примените эту настройку обычным способом своей
   установки. Endpoint `GET /api/infrastructure/metrics` требует `Authorization: Bearer`.
2. Защитите внешний каталог средствами ОС и резервного копирования. На Unix
   каталог `secrets` имеет режим `0700`, файлы `0644` для разных UID контейнеров;
   внешний доступ закрывает каталог. На Windows права обеспечивает NTFS ACL:
   оставьте доступ владельцу, SYSTEM и администраторам. Секреты Compose - файлы,
   они не шифруются Docker Compose на диске.
3. При необходимости измените `.env`: `MONITORING_PROJECT` отделяет несколько
   установок, `GRAFANA_BIND_ADDRESS` по умолчанию `127.0.0.1`, порт `13000`.
   Для прямого доступа из сети задайте адрес нужного интерфейса. За reverse proxy
   можно оставить loopback. Не публикуйте порт Grafana в интернет без ограничения сети.
4. Запустите комплект вручную:

```sh
docker compose --env-file /opt/portal-install/monitoring/.env up -d --build
```

Для Windows используйте путь к своему `.env`. Администратор общей Grafana: `admin`,
пароль в `secrets/grafana_admin_password`. Для просмотра панелей вход не нужен.
Администратор управляет источниками и является доверенным оператором установки.

## Портал за reverse proxy в существующей Docker-сети

Если backend доступен только внутри сети своей установки, используйте
`portal-network.compose.yaml`. Имя уже существующей сети задается снаружи через
`PORTAL_NETWORK`; overlay ее не создает и не меняет. К ней подключается только
Prometheus. Grafana, gateway и exporters в эту сеть не входят. Порты TSDB и API
backend для мониторинга публиковать не требуется.

В примере backend имеет DNS-имя `portal` и слушает HTTP на порту `8080` внутри
своей Docker-сети. Это адрес для scrape, а `--portal-origin` и `--grafana-url`
остаются браузерными HTTPS-адресами reverse proxy:

```sh
python3 configure.py --directory /opt/portal-install/monitoring --portal-url http://portal:8080 --portal-origin https://portal.example --grafana-url https://charts.example
```

Добавьте в созданный внешний файл `/opt/portal-install/monitoring/.env` строку с
фактическим именем сети вашей установки:

```dotenv
PORTAL_NETWORK=portal-stack_default
```

Затем проверьте конфигурацию и запустите отдельный проект мониторинга:

```sh
docker compose --env-file /opt/portal-install/monitoring/.env -f compose.yaml -f portal-network.compose.yaml config --quiet
docker compose --env-file /opt/portal-install/monitoring/.env -f compose.yaml -f portal-network.compose.yaml up -d --build
```

Этот же набор `-f` нужен при следующих обновлениях и остановке проекта. Сеть
должна уже существовать, а backend - иметь в ней указанный alias и порт.
После повторного `configure.py` снова задайте `PORTAL_NETWORK` во внешнем `.env`
или передавайте его переменной окружения. Overlay можно сочетать с профилем
`details` и `linux-exporters.compose.yaml`.

## Общая TSDB с существующей ролью observability

Этот вариант добавляет только `aggregate-gateway` и отдельную публичную
`grafana-overview` к проекту `observability/compose.yaml`. Существующие Prometheus,
его том `prometheus-data`, закрытая Grafana, Loki и Alloy сохраняются. Команда
Prometheus наследуется полностью, включая OTLP и remote-write receivers. Отдельные
TSDB и Loki для мониторинга серверов не создаются. Основной `compose.yaml` из
этого каталога и профиль `details` в этом варианте не используются.

Установите зависимость для чтения произвольного существующего YAML и подготовьте
внешнюю конфигурацию. Следующие команды выполняются **из корня checkout**:

```sh
python3 -m pip install -r deployment/monitoring/requirements.txt
python3 deployment/monitoring/configure.py --directory /opt/portal-install/monitoring --portal-url http://portal:8080 --portal-origin https://portal.example --grafana-url https://charts.example --existing-prometheus-config observability/prometheus.yaml
```

В `--existing-prometheus-config` передайте фактический конфигурационный файл
уже работающей установки, если он отличается от поставляемого примера.
Скрипт не меняет исходник и сохраняет его точную копию во внешнем
`prometheus.original.yaml` при первом вызове. В итоговый `prometheus.yaml` переходят
все существующие настройки, включая `storage`, `otlp`, `remote_write`,
`rule_files`, интервалы и сторонние scrape jobs. Добавляется управляемый job
`portal-infrastructure` с Bearer token и интервалом 20 секунд. Повтор заменяет
только этот job, без дублей; при отсутствии также добавляется file discovery для
необязательных Linux exporters. Комментарии YAML в итоговом JSON/YAML не
переносятся, но остаются в точной копии оригинала.

Если оригинал ссылается на файлы относительными путями, сохраните прежние mounts
и пути внутри контейнера. Файл конфигурации в контейнере остается по адресу
`/etc/prometheus/prometheus.yaml`. Overlay заменяет только mount конфигурации и
добавляет секрет; параметры запуска Prometheus не переопределяются.

Используйте прежний env-файл observability, чтобы сохранить `OBS_PROJECT_NAME`,
порты, пароли, retention и имена томов. Второй env-файл добавляет настройки
общих панелей. Внешний `PORTAL_NETWORK` нужен только если подключается
`portal-network.compose.yaml`:

```sh
docker compose --env-file /opt/portal-install/observability/installation.env --env-file /opt/portal-install/monitoring/.env -f observability/compose.yaml -f deployment/monitoring/observability.compose.yaml -f deployment/monitoring/portal-network.compose.yaml config --quiet
docker compose --env-file /opt/portal-install/observability/installation.env --env-file /opt/portal-install/monitoring/.env -f observability/compose.yaml -f deployment/monitoring/observability.compose.yaml -f deployment/monitoring/portal-network.compose.yaml up -d --build
```

Без внешней сети уберите последний `-f` и настройте доступный из контейнера
`--portal-url`. Если ранее использовался `observability/compose.shared.yaml`,
сохраните его в наборе `-f` для прежней сети Alloy. Не добавляйте
`observability/compose.prometheus.yaml`: TSDB в этом комплекте не публикуется.
Перед применением проверьте, что старый набор файлов не публиковал Prometheus
и не добавлял другие маршруты к его API. Все дальнейшие update/stop выполняйте
тем же полным набором файлов, иначе новые сервисы останутся вне выбранной модели.
Стандартный `observability/role.py start/update` этот overlay автоматически не
подключает; для данного варианта используйте приведенные Compose-команды.

Публичный вход и его панели доступны на `GRAFANA_PORT` с отдельным паролем
администратора. Существующий закрытый вход остается на `OBS_GRAFANA_PORT` с
прежними пользователями и источниками Prometheus/Loki. Анонимность в нем overlay
явно выключает. Его данные не подключаются к публичной Grafana. Для TSDB действуют
существующие `OBS_METRICS_RETENTION` и `OBS_METRICS_SIZE`; параметры
`METRICS_RETENTION*` нового внешнего env здесь не меняют retention.

## Панели и ссылки

Сводная панель: `<grafana_url>/d/portal-overview/portal-overview?orgId=1`.
Выбор сервера и периода сохраняется в URL:

```text
<grafana_url>/d/portal-overview/portal-overview?orgId=1&var-host=host-1&from=now-1h&to=now
<grafana_url>/d-solo/portal-overview/portal-overview?orgId=1&panelId=1&var-host=host-1&from=now-1h&to=now
```

Для точного UTC-интервала `from`/`to` принимают Unix milliseconds. Значения host
нужно URL-кодировать. Оси времени используют часовую зону браузера, как портал.
UID `portal-overview`, переменная `host`, номера панелей:

| panelId | Данные |
|---|---|
| 1 | CPU, проценты |
| 2 | Занятая и общая память, байты |
| 3 | Свободное и общее место на диске Docker, байты |
| 4 | Число кандидатов на очистку и оценка освобождаемых байт, разные оси |
| 5 | Unix timestamp последнего снимка, UTC |
| 6 | Полнота снимка: 1 полный, 0 неполный |
| 7 | Кеш сборки Docker: всего и потенциально освобождаемо, байты |

Кеш сборки показан отдельно от кандидатов на очистку. Его размер и потенциально
освобождаемый объем не прибавляются к остаткам панели 4: данные могут пересекаться,
а решение об очистке кеша зависит от последующих сборок.

API передает браузеру `grafana_url` из переменной `PORTAL_GRAFANA_URL`.
Панели грузятся по прямой ссылке и через iframe. Плашки ресурсов портала получают
данные из того же снимка backend. При недоступном Prometheus/Grafana панели
показывают ошибку или отсутствие данных; это не означает нулевое потребление
или отсутствие остатков. Снимок с давним timestamp нельзя считать свежим даже
при успешном scrape; нулевой `snapshot_complete` означает неполную проверку.

## Контракт сбора

По умолчанию scrape идет раз в 20 секунд. Публичные gauges имеют единственную
метку `host`, соответствующую стабильному `target_host` портала:

```text
portal_host_cpu_percent
portal_host_memory_used_bytes
portal_host_memory_total_bytes
portal_host_disk_free_bytes
portal_host_disk_total_bytes
portal_docker_candidates
portal_docker_reclaimable_bytes
portal_docker_build_cache_bytes
portal_docker_build_cache_reclaimable_bytes
portal_host_snapshot_timestamp_seconds
portal_host_snapshot_complete
```

Приватные `portal_container_cpu_percent` и `portal_container_memory_used_bytes`
также сохраняются в общей TSDB, но gateway их не пропускает. Фактические метки
контейнеров и связи со стендами определяет backend. ID прогона не добавляется ко
всем рядам хоста. Нагрузочные метрики и их отдельные панели - последующее расширение.

## Закрытые детали и Linux exporters

Для операторов запустите профиль `details`. По умолчанию закрытый вход доступен
только на `127.0.0.1:13001`; пароль в `secrets/grafana_details_password`:

```sh
docker compose --env-file /opt/portal-install/monitoring/.env --profile details up -d --build
```

В `.env` доступны `DETAILS_URL`, `DETAILS_BIND_ADDRESS`, `DETAILS_PORT`. Общая
Grafana продолжает работать независимо от этого профиля. В закрытой Grafana
преднастроен источник `portal-private-source`; Explore доступен после входа.

Дополнительный файл `linux-exporters.compose.yaml` предназначен только для
реального Linux-хоста с обычным Docker. На Windows/macOS он измерял бы VM
Docker Desktop, поэтому не входит в основной комплект. cAdvisor требует
привилегий и read-only доступа к системным каталогам, включая Docker socket
в `/var/run`. При rootless Docker, ином data-root или отсутствии `/dev/disk`
нужно адаптировать mounts. Эти показатели остаются приватными и не заменяют
инвентаризацию, принадлежность и кандидатов на очистку, рассчитанные агентом.

В `exporters.json` внешней установки задайте стабильный ID хоста:

```json
[
  {"targets": ["node-exporter:9100"], "labels": {"host": "host-1", "exporter": "node"}},
  {"targets": ["cadvisor:8080"], "labels": {"host": "host-1", "exporter": "cadvisor"}}
]
```

Затем на Linux:

```sh
docker compose --env-file /opt/portal-install/monitoring/.env -f compose.yaml -f linux-exporters.compose.yaml --profile linux-exporters --profile details config --quiet
docker compose --env-file /opt/portal-install/monitoring/.env -f compose.yaml -f linux-exporters.compose.yaml --profile linux-exporters --profile details up -d --build
```

Для удаленных Linux exporters используйте их адреса во внутренней сети установки
в том же `exporters.json`; сетевой доступ и TLS/аутентификацию обеспечьте на хостах.
Сводная Grafana не получает ни имен, ни меток этих рядов.

## История, обновление и остановка

По умолчанию TSDB хранит 30 дней, лимит блоков - 4 GB. Параметры `.env`:
`METRICS_RETENTION`, `METRICS_RETENTION_SIZE`; срабатывает первое ограничение.
Лимит размера не является жесткой квотой файловой системы: WAL, head и временная
компактация требуют запаса места. Данные и база Grafana находятся в именованных
томах отдельного проекта. Для бэкапа сохраняйте конфигурацию установки, секреты
и тома согласованным способом. После истечения retention итоговые отчеты
прогонов остаются в портале, история ресурсов может быть уже недоступна.

```sh
docker compose --env-file /opt/portal-install/monitoring/.env pull
docker compose --env-file /opt/portal-install/monitoring/.env up -d --build
docker compose --env-file /opt/portal-install/monitoring/.env down
```

Остановка сохраняет тома. `down -v` удаляет историю и здесь не используется.
Для секретов меняйте исходные файлы явно и пересоздавайте только нужные сервисы;
при смене metrics token одновременно обновляйте backend. Смена файла начального
пароля Grafana после первого запуска не меняет уже сохраненный пароль: меняйте
его через UI/штатный CLI Grafana. Ключи шифрования сохраняйте при переносе томов.

## Проверка без запуска контейнеров

```sh
python -B -m unittest discover -s tests -v
docker compose --env-file /opt/portal-install/monitoring/.env config --quiet
```

Тесты проверяют границу доступа gateway, discovery, очистку ответов, диапазоны
запросов, соответствие панелей контракту, CSP, пути и сохранение секретов при
повторной настройке, отделение кеша сборки от остатков, подключение только
Prometheus к внешней сети портала и обязательность `PORTAL_NETWORK` для overlay.
Проверяется также сохранение источников, тома TSDB, OTLP/remote-write flags и
закрытого входа при объединении с observability, повторный merge конфигурации и
фильтрация одинаковых имен метрик из других jobs.
Docker manifest inspect подтвердил наличие linux/amd64 и
linux/arm64 у образов `grafana/grafana:13.4.0`, `prom/prometheus:v3.13.7`,
`python:3.12-alpine`, `prom/node-exporter:v1.10.2`, `ghcr.io/google/cadvisor:0.55.1`.
На временной локальной установке с Docker Desktop проверены сбор метрик,
запуск Prometheus, встроенные панели и гостевой доступ Grafana в Chrome.
При переносе на сервер повторите проверку с адресами и сертификатами установки.

При первом старте проверьте CPU/RAM/диск/остатки с выбранным host и периодом,
анонимный direct URL и iframe с разрешенного origin. Через публичный datasource
запросы `up`, `{__name__=~".*"}`, контейнерной метрики и `/api/v1/targets` должны
завершаться отказом; `/labels`, `/series`, `/metadata` не должны раскрывать
`job`, `instance`, project, container или run. Закрытый вход должен требовать
аутентификацию; отключение мониторинга не должно влиять на работу портала.

Источники формата и настроек:
[Prometheus API](https://prometheus.io/docs/prometheus/latest/querying/api/),
[конфигурация Prometheus](https://prometheus.io/docs/prometheus/latest/configuration/configuration/),
[анонимный доступ Grafana](https://grafana.com/docs/grafana/latest/setup-grafana/configure-access/configure-authentication/anonymous-auth/),
[настройки Grafana](https://grafana.com/docs/grafana/latest/setup-grafana/configure-grafana/).
