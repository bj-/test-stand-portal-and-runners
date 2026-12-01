# Web runner

Chromium открывает `/` адреса `RUN_TARGET` и проверяет title `Stand Demo`,
единственный h1 с текстом `Stand Demo` и `[data-testid="ready"]` с текстом
`ready`. Учебный HTTP-стенд предоставляет эту нейтральную страницу.

Команды из корня репозитория (Python 3.12+, Docker и Compose v2):

```console
python -m runners --config examples/config-repo/runners-web.json install
python -m runners --config examples/config-repo/runners-web.json check
python -m runners --config examples/config-repo/runners-web.json run
python -m runners --config examples/config-repo/runners-web.json status
python -m runners --config examples/config-repo/runners-web.json logs
python -m runners --config examples/config-repo/runners-web.json stop
python -m runners --config examples/config-repo/runners-web.json update
```

Скопируйте пример конфигурации во внешний каталог и задайте адрес своего стенда
и внешний каталог результатов. `install` собирает образ, `check` проверяет
готовность окружения, `run` запускает проверки, `update` обновляет образ,
`stop` останавливает контейнеры. Тестовый контейнер завершается после прогона.

Независимая сборка: `docker build -f runners/web/Dockerfile -t stand-runner-web .`.
Build context — корень репозитория. ENTRYPOINT не требует аргументов.
Используются официальный образ `mcr.microsoft.com/playwright/python:v1.64.1-noble`
и соответствующий пакет `playwright==1.64.1` по
[инструкции Playwright](https://playwright.dev/python/docs/docker).
Общий driver передаёт `RUN_TARGET` (HTTP(S) base URL), `RUN_ID`,
`RUN_OPTIONS` (JSON object), `RUN_OUTPUT=/results` и монтирует внешний каталог
результатов в `/results`. Запросы браузера содержат `X-Run-ID`.
Для Linux UID можно задать через Compose `user`; каталог результатов должен
быть доступен этому UID для записи. HOME — `/tmp`.

Опции: `expected_title`, `expected_heading`, `expected_ready` (непустые строки),
`timeout_seconds` (больше 0, максимум 120; по умолчанию 10).
`{"expected_title":"unexpected"}` воспроизводит ошибку проверки на учебном стенде.
Неизвестные опции отклоняются импортируемой функцией `settings.validate_options`.

Атомарный `checks.json` содержит `checks` (`name`, `passed`, `duration` в секундах,
`message`). При ошибке сохраняются `failure.png`, `trace.zip` и `console.json`;
если страница недоступна для снимка, это отмечается в `console.json`.
Успешный прогон сохраняет `console.json` и удаляет trace из памяти браузера.
Exit 0 — успех, 1 — ошибка утверждения, 2 — ошибка инфраструктуры или конфигурации.
Driver создаёт общие JUnit, Allure и отчёт. Проверки без браузера и Docker:
`python -m unittest runners.web.test_adapter`.
