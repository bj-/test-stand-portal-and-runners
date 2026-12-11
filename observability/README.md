# Наблюдаемость

Опциональная отдельная роль: Grafana 12.1.1, Prometheus 3.5.0 с собственной TSDB,
Loki 3.5.3 и Alloy 1.10.2. Docker socket не монтируется. Стенд и раннеры сохраняют
свои локальные логи и артефакты независимо от этой роли. Нужны Python 3.12+,
Docker Engine и Compose v2+. Команды ниже выполняются из корня поставки.

## Установка и жизненный цикл

Храните файл установки вне checkout. `install` создаёт его с новым паролем только
при отсутствии файла и загружает pinned-образы; контейнеры запускает `start`.
Повтор `install` сохраняет файл, пароль и target. На Windows ограничьте ACL файла
учётной записью владельца установки. `env.example` содержит все параметры.

```powershell
python observability/role.py --env-file C:/stand-data/monitoring/installation.env install --stand-target host.docker.internal:18080
python observability/role.py --env-file C:/stand-data/monitoring/installation.env check
python observability/role.py --env-file C:/stand-data/monitoring/installation.env start
python observability/role.py --env-file C:/stand-data/monitoring/installation.env health
python observability/role.py --env-file C:/stand-data/monitoring/installation.env logs
python observability/role.py --env-file C:/stand-data/monitoring/installation.env update
python observability/role.py --env-file C:/stand-data/monitoring/installation.env stop
```

На Linux укажите свой абсолютный путь к env. `check` выполняет Compose config без
daemon и не создаёт каталогов. Для первого check можно скопировать `env.example`
в выбранный каталог и заменить пароль. `health` проверяет Grafana `/api/health`,
Prometheus `/-/ready` и Loki `/ready` через authenticated Grafana datasource proxy,
а также Alloy `/-/ready`. После старта повторяйте health до готовности сервисов.
`logs` выводит последние 200 строк контейнеров; это диагностика самой роли.

`update` загружает версии из Compose и выполняет `up -d`. Для перехода на новую
версию сначала обновите checkout и сделайте backup volumes. `stop` останавливает
контейнеры без удаления volumes. Сохранение данных обеспечивает неизменное
`OBS_PROJECT_NAME`; новая установка должна получить другое имя и свободные порты.
Grafana хранит учётные записи в volume: изменение env-пароля после первой
инициализации не сбрасывает пароль существующего пользователя.

## Адреса и конфигурация

| Переменная | По умолчанию | Контракт |
| --- | --- | --- |
| `OBS_PROJECT_NAME` | `stand-observability` | Имя независимого Compose проекта и префикс volumes |
| `OBS_ENVIRONMENT` | `dev` | Окружение метрик стенда и всех принятых логов |
| `OBS_BIND_ADDRESS` | `127.0.0.1` | Bind опубликованных портов |
| `OBS_GRAFANA_PORT` | `3000` | Grafana `http://127.0.0.1:3000`, dashboard `/d/stand-observability` |
| `OBS_OTLP_PORT` | `4318` | OTLP HTTP metrics `http://127.0.0.1:4318/v1/metrics` |
| `OBS_INFLUX_PORT` | `8086` | Influx line protocol `http://127.0.0.1:8086/write?db=jmeter` |
| `OBS_LOGS_PORT` | `3500` | HTTP Loki push `http://127.0.0.1:3500/loki/api/v1/push` |
| `OBS_ALLOY_PORT` | `12345` | Alloy readiness `http://127.0.0.1:12345/-/ready` |
| `STAND_METRICS_TARGET` | пусто | Явный `host:port`, без схемы и пути; Alloy опрашивает `/metrics` каждые 5s |
| `OBS_SHARED_NETWORK` | пусто | Подключить Alloy к существующему external bridge через `compose.shared.yaml` |
| `OBS_EXPOSE_PROMETHEUS` | выключено | `1` подключает `compose.prometheus.yaml` |
| `OBS_PROMETHEUS_PORT` | `9090` | Необязательный опубликованный Prometheus UI/API |

По умолчанию Grafana — единственный опубликованный UI хранения. Приёмники и Alloy
admin доступны на loopback. Для разнесённых хостов задайте доступный bind и адрес
явно; loopback другого хоста недоступен. У приёмников нет аутентификации/TLS:
для удалённой сети используйте защищённый транспорт или proxy своей установки.
Не публикуйте их в открытый интернет. Переменные процесса перекрывают env-файл.

Нейтральный стенд на опубликованном порту: `STAND_METRICS_TARGET=host.docker.internal:18080`.
Compose добавляет host gateway для Linux. Для split на одном Docker задайте
`OBS_SHARED_NETWORK` равным существующему bridge стенда и
`STAND_METRICS_TARGET=<network-alias-стенда>:<container-port>`. Роль не создаёт и не
удаляет external bridge. На shared bridge раннеры используют
`http://alloy:4318`, `http://alloy:8086/write?db=jmeter` и
`http://alloy:3500/loki/api/v1/push`. На разных хостах используйте явный сетевой
адрес приёмника и опубликованные порты. Несколько monitoring-проектов на одном
bridge требуют уникальных aliases вместо общего `alloy`.

## Метрики движков

k6 1.0.0 использует output `experimental-opentelemetry`, HTTP/protobuf и базовый endpoint Alloy:

```text
K6_OTEL_EXPORTER_TYPE=http
K6_OTEL_HTTP_EXPORTER_ENDPOINT=127.0.0.1:4318
K6_OTEL_HTTP_EXPORTER_INSECURE=true
K6_OTEL_METRIC_PREFIX=k6_
```

Раннер сам выбирает output и переменные закрепленной версии. Более новые версии
k6 используют `opentelemetry` и `K6_OTEL_EXPORTER_PROTOCOL=http/protobuf`.
`run_id` сохраняется как OTLP attribute; Alloy устанавливает `engine=k6` для всех
метрик OTLP-входа. Ресурсные attributes `engine`, `run_id`, `environment`, если
движок их отправляет, Prometheus также поднимает в labels. Не используйте этот
вход для других движков. HTTP exporter endpoint k6 — `host:port`, без схемы.

JMeter: Backend Listener
`org.apache.jmeter.visualizers.backend.influxdb.InfluxdbBackendListenerClient`,
`influxdbUrl=http://127.0.0.1:8086/write?db=jmeter`,
`application=stand-<run_id>`, `measurement=jmeter`, `summaryOnly=false`.
Alloy принимает `/write` (также `/api/v2/write`), преобразует line protocol в OTLP
и добавляет `engine=jmeter`. InfluxDB не запускается, `db` игнорируется.
Встроенный Listener использует `AlloyJMeterSender` из образа JMeter.
Он передает поле `count` под именем `requests` — приемник резервирует `count`
для histogram и иначе отклоняет точки с результатами запросов.
Встроенный Backend Listener использует interval aggregates; его процентили нельзя
объединять с распределениями k6.

Оба входа отправляют OTLP в `http://prometheus:9090/api/v1/otlp/v1/metrics`.
Метрики стенда Alloy scrape отправляет через Prometheus remote write, сохраняются
`stand_ready`, `stand_http_requests_total` и стандартные `process_*`.
Dashboard показывает ready, scrape up, CPU, RSS, запросы стенда и отдельные
таблицы и графики метрик каждого движка. Таблицы показывают реальные имена после OTLP
преобразования. Для графиков Explore (datasource UID `prometheus`):

```promql
sum(rate(stand_http_requests_total[1m]))
{engine="k6", __name__=~"k6_.*http_reqs.*"}
{engine="k6", __name__=~"k6_.*http_req_duration.*"}
{engine="k6", __name__=~"k6_.*http_req_failed.*"}
{engine="jmeter", application="stand-<run_id>", __name__=~"jmeter.*"}
```

JMeter таблица содержит requests, ошибки, avg, pct95 раздельно по transaction/status
в соответствии с полями Backend Listener. Фильтруйте конкретное имя из таблицы
для графика. Requests — число за интервал, а не монотонный counter для `rate()`.

## Логи и связь с прогоном

Отправитель явно POST-ит Loki JSON push в Alloy. Автоматического чтения Docker
логов нет. `environment` устанавливает Alloy, допустимые `service`:
`portal`, `stand`, `stand-worker`, `api`, `web`, `mobile`, `load`, `events`,
`observability`; `level`: `debug`, `info`, `warn`, `error`.
Записи с другими service/level отбрасываются, остальные labels удаляются.
Индекс ограничен этими тремя метками; `run_id` хранится внутри JSON-строки,
поэтому один новый прогон не создаёт новый Loki stream.

```json
{"streams":[{"stream":{"service":"load","level":"info"},"values":[["<unix-nanoseconds>","{\"run_id\":\"sample-run\",\"message\":\"completed\"}"]]}]}
```

Explore (datasource UID `loki`) или поле Run ID dashboard:

```logql
{environment="dev",service="load",level="info"} | json | run_id="sample-run"
```

## Данные и лимиты

Именованные volumes `grafana-data`, `prometheus-data`, `loki-data`, `alloy-data`
принадлежат только этому Compose проекту. Они сохраняют настройки/учётные записи,
TSDB, log chunks/index/compactor и Alloy WAL соответственно.
`OBS_METRICS_RETENTION=7d` и `OBS_METRICS_SIZE=2GB` ограничивают TSDB по времени и
размеру (срабатывает первый предел). Это не квота всего Docker volume: WAL и
текущий head занимают дополнительное место.
`OBS_LOG_RETENTION=168h` задаёт retention Loki (минимум 24h, удаление асинхронное),
`OBS_LOG_RATE_MB=4` — приём MB/s, burst 8 MB, максимум 1000 streams.
Для жёсткого ограничения диска Loki задайте квоту filesystem/volume на Docker-хосте;
в Compose нет переносимого размера named volume. Проверяйте свободный диск и
подбирайте retention/rate по объёму установки. Остановка ничего не очищает.

## Проверка и первичная документация

`python -m unittest discover -s observability -p "test_*.py"` проверяет lifecycle
без daemon; `role.py ... check` проверяет Compose interpolation. Они не доказывают
доставку данных: приёмка требует запуска роли, обоих движков, target и log push,
затем запросов Prometheus и Loki через Grafana.

- [Compose production](https://docs.docker.com/compose/how-tos/production/)
- [Prometheus TSDB](https://prometheus.io/docs/prometheus/latest/storage/)
- [Prometheus OTLP endpoint](https://prometheus.io/docs/guides/opentelemetry/)
- [k6 OTLP настройки](https://grafana.com/docs/k6/latest/results-output/real-time/opentelemetry/)
- [JMeter Backend Listener](https://jmeter.apache.org/usermanual/realtime-results.html)
- [Alloy InfluxDB receiver](https://grafana.com/docs/alloy/latest/reference/components/otelcol/otelcol.receiver.influxdb/)
- [Upstream receiver: /write, precision и ответы](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/v0.128.0/receiver/influxdbreceiver)
- [Alloy Loki push API](https://grafana.com/docs/alloy/latest/reference/components/loki/loki.source.api/)
- [Loki retention](https://grafana.com/docs/loki/latest/operations/storage/retention/)
