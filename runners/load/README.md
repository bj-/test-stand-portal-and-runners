# Нагрузочный раннер k6 и JMeter

Два независимо собираемых образа используют один [контракт CLI/CI](../README.md).
Штатный сценарий проверяет `GET /health` без редиректов. Не предназначен для оценки
предельной пропускной способности. Цель должна быть в allowlist, а каждый запуск
требует отдельного `--confirm-target`. События Git и CI нагрузку не запускают.

| Движок | Версия | Сценарий | Сырые артефакты |
| --- | --- | --- | --- |
| k6 | 1.0.0 | `health.js` | `summary.json`, `engine.log` |
| Apache JMeter | 5.6.3 | `health.jmx`, без GUI | `results.jtl`, `jmeter.log`, `html/index.html` |

Из корня поставки:

```sh
python -m runners --config /opt/demo/runners-k6.json check
python -m runners --config /opt/demo/runners-k6.json install
python -m runners --config /opt/demo/runners-k6.json run --confirm-target http://stand.example.invalid:18080
```

Для JMeter используйте `runners-jmeter.json`. Эти конфиги есть в
[шаблоне инвентаря](../../examples/config-repo/README.md). Профиль выбирает
закрепленный адаптер и получает включенный в него сценарий. В профиле задаются
`vus` (1–5), `duration_seconds` (5–60), `max_error_rate` (0–1) и
`max_p95_ms` (1–60000). Каждый VU отправляет не более одного запроса в секунду.
Максимум 300 запросов за прогон, параллельные VU не синхронизируют паузы.

Оба адаптера сохраняют показатели ошибки и p95, но p95 рассчитывается по-разному.
k6 использует распределение `http_req_duration`, JMeter считает ближайший ранг по
строкам JTL. Не объединяйте их в одну серию. HTTP 200 означает успешный ответ.
Адаптер переводит сбой исполнения в код 2, нарушение порога в код 1. JUnit,
`report.md` и `allure-report.html` создаются общим раннером. Родной JMeter HTML
остается в `html/`, Allure хранится отдельно.

Настройки наблюдаемости задаются отдельно от запуска:

- k6 передает метрики HTTP/protobuf в `otlp_endpoint` вида `alloy:4318` с
  тегом `run_id`. В 1.0.0 output называется `experimental-opentelemetry`.
- JMeter Backend Listener передает InfluxDB line protocol в `influx_url` вида
  `http://alloy:8086/write`, с `application=stand-<run_id>`.
  Поставляемый `AlloyJMeterSender` переименовывает интервальное поле `count`
  в `requests`, потому что приемник иначе читает его как часть гистограммы.
  InfluxDB и сторонние плагины не нужны. При пустом `influx_url` listener выключен.
- Если адреса не заданы, прогоны и локальные отчеты работают без наблюдаемости.
  Доставка проверяется в [Grafana](../../observability/README.md).

Для обновления используйте `update`, для завершения текущего запуска
`stop --run-id RUN_ID`. Движок ограничен по времени, штатная остановка оставляет
частичные артефакты. Конкретный образ можно собрать отдельно через
`runners/load/Dockerfile.k6` или `runners/load/Dockerfile.jmeter` с контекстом корня.
Архив JMeter проверяется по SHA512, Java-адаптер компилируется в отдельном build-слое.

[Backend Listener Apache JMeter](https://jmeter.apache.org/usermanual/realtime-results.html) ·
[Экспортер k6 1.0.0](https://github.com/grafana/k6/blob/v1.0.0/internal/output/opentelemetry/config.go)
