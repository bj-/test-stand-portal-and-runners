# Независимые раннеры

API, Web, mobile и нагрузочные адаптеры имеют один внешний цикл для CLI/CI. Нужны
Python 3.12+, локальный Docker Engine с Linux-контейнерами и Compose v2. Роль
не требует портала, каталога исходников или Docker socket внутри контейнера.

```sh
python -m runners --config /opt/demo/runners-api.json check
python -m runners --config /opt/demo/runners-api.json install
python -m runners --config /opt/demo/runners-api.json run --deployment /opt/ci/deployment.json
python -m runners --config /opt/demo/runners-api.json status --run-id RUN_ID
python -m runners --config /opt/demo/runners-api.json logs --run-id RUN_ID
python -m runners --config /opt/demo/runners-api.json stop --run-id RUN_ID
python -m runners --config /opt/demo/runners-api.json update
```

`check` валидирует конфигурацию и Compose и не запускает контейнеры. `install`
готовит независимый workspace и собирает только выбранный адаптер с Allure reporter.
`run` занимает один временный контейнер. `stop` адресуется к своему `run_id`; он не
удаляет результаты и не останавливает стенд. `update` пересобирает указанный адаптер
из выбранного checkout. Предыдущие результаты сохраняются.

`base_url` должен быть доступен с хоста раннера и из его контейнера. Для API, Web
и нагрузки драйвер проверяет заданный путь готовности перед запуском. Переданный
`--deployment` связывает прогон с новой готовой сборкой и ее версиями. Передается
сам JSON, не каталог сборки. У mobile адресом является Appium, а `--deployment`
только добавляет идентичность сборки. Режим без девайса проверяет `/status`.

Результаты располагаются в `workspace/runs/<run_id>`:

- `results.json` и `junit.xml` для CI, `report.md` и `allure-report.html` для просмотра;
- `adapter.log`, `runner.log`, сырые артефакты и `checks.json` адаптера;
- код 0 означает успех, 1 означает отказ проверки, 2 означает ошибку исполнения,
  отмену или несобранный Allure. `run_id` одинаков в отчете и логе Grafana при наличии
  `log_push_url`. Сбой отправки логов не отменяет прогон.

[API](api/README.md) · [Web](web/README.md) · [Mobile](mobile/README.md) · [k6 и JMeter](load/README.md)

Нагрузка требует `--confirm-target` с точным адресом из своего allowlist. События
не запускают нагрузку. Штатные адаптеры дают ограниченные сценарии и контракт
расширения, а не принимают произвольный shell или скрипт из запроса CI.
