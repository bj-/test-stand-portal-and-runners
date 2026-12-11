# API runner

Образ использует Python 3.12 и существующий модуль
`examples/http-smoke/runner.py`: `/health` должен возвращать HTTP 200 и
`{"status":"ok"}`, `/version` — HTTP 200 и `{"version":"1.0.0"}`.
Проверка доступности `/health` выполняется перед утверждениями. Она передаёт
`X-Run-ID`; сам smoke-модуль принимает только URL, путь и ожидаемое тело.
`RUN_ID` также печатается в журнал запуска.

Команды из корня репозитория (Python 3.12+, Docker и Compose v2):

```console
python -m runners --config examples/config-repo/runners-api.json install
python -m runners --config examples/config-repo/runners-api.json check
python -m runners --config examples/config-repo/runners-api.json run
python -m runners --config examples/config-repo/runners-api.json status
python -m runners --config examples/config-repo/runners-api.json logs
python -m runners --config examples/config-repo/runners-api.json stop
python -m runners --config examples/config-repo/runners-api.json update
```

Скопируйте пример конфигурации во внешний каталог и задайте адрес своего стенда
и внешний каталог результатов. `install` собирает образ, `check` проверяет
готовность окружения, `run` запускает проверки, `update` обновляет образ,
`stop` останавливает контейнеры. Тестовый контейнер завершается после прогона.

Независимая сборка: `docker build -f runners/api/Dockerfile -t stand-runner-api .`.
Build context — корень репозитория. ENTRYPOINT не требует аргументов.
Общий driver передаёт `RUN_TARGET` (HTTP(S) base URL), `RUN_ID`,
`RUN_OPTIONS` (JSON object), `RUN_OUTPUT=/results` и монтирует внешний каталог
результатов в `/results`. Для Linux UID можно задать через Compose `user`;
каталог результатов должен быть доступен этому UID для записи. HOME — `/tmp`.

Опции: `expected_version` (непустая строка, по умолчанию `1.0.0`),
`readiness_seconds` (0–300, по умолчанию 0). Например,
`{"expected_version":"unexpected"}` даёт воспроизводимую ошибку утверждения
на учебном стенде; `{"readiness_seconds":30}` включает ожидание доступности.
Неизвестные опции отклоняются импортируемой функцией `settings.validate_options`.

Результат — атомарный `checks.json` с массивом `checks` (`name`, `passed`,
`duration` в секундах, `message`). Exit 0 означает успех, 1 — несовпадение
HTTP-ответа с ожиданием, 2 — ошибку конфигурации, доступности или записи результата.
Общие JUnit, Allure и отчёт создаёт driver. Проверки без сети и Docker:
`python -m unittest runners.api.test_adapter`.
