# Mobile runner

По умолчанию runner проверяет только Appium `GET /status`: HTTP 200, объект
`value` и boolean `ready=true`. Это проверка доступности сервера Appium.
Она не проверяет подключённое устройство, приложение или мобильный сценарий;
в результате всегда записывается `metrics.device_verified=false`.

Команды из корня репозитория (Python 3.12+, Docker и Compose v2):

```console
python -m runners --config examples/config-repo/runners-mobile.json install
python -m runners --config examples/config-repo/runners-mobile.json check
python -m runners --config examples/config-repo/runners-mobile.json run
python -m runners --config examples/config-repo/runners-mobile.json status
python -m runners --config examples/config-repo/runners-mobile.json logs
python -m runners --config examples/config-repo/runners-mobile.json stop
python -m runners --config examples/config-repo/runners-mobile.json update
```

Скопируйте пример конфигурации во внешний каталог и задайте Appium base URL
и внешний каталог результатов. `install` собирает образ, `check` проверяет
готовность окружения, `run` запускает проверки, `update` обновляет образ,
`stop` останавливает контейнеры. Appium, его драйвер, устройство и приложение
подготавливаются отдельно. Тестовый контейнер завершается после прогона.

Независимая сборка: `docker build -f runners/mobile/Dockerfile -t stand-runner-mobile .`.
Build context — корень репозитория. ENTRYPOINT не требует аргументов.
Общий driver передаёт `RUN_TARGET` (HTTP(S) Appium base URL, с `/wd/hub`, если
так настроен сервер), `RUN_ID`, `RUN_OPTIONS` (JSON object), `RUN_OUTPUT=/results`
и монтирует внешний каталог результатов в `/results`. Запросы содержат `X-Run-ID`.
Для Linux UID можно задать через Compose `user`; каталог результатов должен
быть доступен этому UID для записи. HOME — `/tmp`.

Опции: `timeout_seconds` (больше 0, максимум 120; по умолчанию 10),
`create_session` (boolean, по умолчанию false), `capabilities` (JSON object).
Для явного создания и закрытия W3C-сессии нужны одновременно
`create_session=true` и непустой `capabilities`: runner посылает их как
`capabilities.alwaysMatch`, затем выполняет DELETE созданной сессии.
Capabilities берутся только из настроек; автоматического выбора устройства нет.
Без явного флага capabilities отклоняются. Импортируемая функция
`settings.validate_options` отклоняет неизвестные опции и возвращает копию.

Атомарный `checks.json` содержит `checks` (`name`, `passed`, `duration` в секундах,
`message`) и `metrics` с boolean признаками запроса, создания и закрытия сессии.
Диагностика не сохраняет capabilities, session ID, тело ответа или сообщения
исключений сервера. При неудаче DELETE сессия требует закрытия на Appium host;
результат явно сообщает об этой ошибке. Exit 0 — выполнена запрошенная проверка,
2 — ошибка Appium, конфигурации или записи результата. Утверждений мобильного
сценария здесь нет. Общие JUnit, Allure и отчёт создаёт driver.
Проверки без Appium, устройства и Docker: `python -m unittest runners.mobile.test_adapter`.
