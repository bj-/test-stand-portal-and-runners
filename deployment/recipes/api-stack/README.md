# Переносимый рецепт API stack

Dockerfile и runtime-утилиты для Node/pnpm API, TypeORM-миграций, PostgreSQL,
Valkey, S3-совместимого хранилища, Mailpit и необязательного Admin Web UI.
Код приложения, схема БД, его npm registry, настройки, данные и доступы приходят извне.
Это библиотека рецептов в составе общего репозитория под Apache-2.0.

В `compose.yaml` показана нейтральная топология двух API. Это адаптируемый пример:
приложение должно поддерживать указанные переменные, `dist/main`, HTTP root на 3000
и TypeORM data source. Версии образов сохранены из исходного переносимого профиля;
их загрузка и сборка здесь не проверялись. Закрепите разрешенные образы digest-ами
в конфигурации своей установки. Образ `dhi.io/minio` может требовать отдельный доступ;
другой S3-образ потребует своего UID и способа чтения конфигурации.

| Вход | Назначение |
| --- | --- |
| `API_STACK_RECIPE` | Абсолютный каталог этого рецепта из выбранной публичной ревизии |
| `API_STACK_CONFIG` | Абсолютный внешний каталог JSON-конфигурации; см. `config.example/` |
| `CONTEXT_ADMIN_API`, `CONTEXT_MOBILE_API` | Чистые экспорты выбранных SHA API |
| `CONTEXT_MIGRATIONS` | Чистый экспорт выбранного SHA миграций |
| `CONTEXT_ADMIN_WEB_UI` | Экспорт UI, нужен только для UI overlay |
| `OUTPUT_DIR` | Каталог конкретного запуска; runtime читает `output-bindings.json` |
| `API_BUILD_SCRIPT` | Скрипт package.json для API, по умолчанию `build` |

Dockerfile API и миграций всегда задаются абсолютным путем из `API_STACK_RECIPE`,
а build context остается экспортом приложения. `Dockerfile.tools` использует
контекст самого рецепта. UI использует контекст экспорта UI. Это позволяет хранить
приватные декларации отдельно от публичных инструментов и не требует приватного remote
при доставке заранее экспортированных исходников/готовых образов.

Для портала можно добавить Git-компонент `stand-tools` и закрепить его на проверенном ref.
Тогда `API_STACK_RECIPE=$CONTEXT_STAND_TOOLS/deployment/recipes/api-stack`.
Поле `compose.component` оставьте равным компоненту приватной конфигурации:
его экспорт содержит compose, JSON приложения, fixtures и lifecycle-декларации.
Не подменяйте его публичным компонентом: иначе относительные приватные конфиги исчезнут.
Альтернатива - материализовать этот каталог из контролируемого публичного артефакта
и передать `API_STACK_RECIPE` извне. Сам рецепт ничего не клонирует и не делает fetch.
Managed runtime очищает окружение и сохраняет только свой allowlist и создаваемые
`CONTEXT_*`, `STAND_SHA_*`, `STAND_PARAM_*`. Поэтому его приватный compose должен
ссылаться прямо на `CONTEXT_STAND_TOOLS`/свой контекст, а не ожидать наследования
`API_STACK_RECIPE` или `API_STACK_CONFIG` из shell. Материализованный каталог также
должен попасть внутрь prepared workspace: внешние bind/build paths и ссылки
managed runtime отклоняет. UI-only compose с внешней сетью предназначен для
автономной установки; managed runtime запрещает external networks.

Сначала скопируйте `config.example/` в каталог установки. Заполните JSON приложения
и `migrationRevision` полным выбранным SHA миграций. Внешний compose overlay задает
переменные приложения, приватный registry и его собственные healthcheck/seed.
Для npm registry передайте BuildKit secret `npmrc` в `build.secrets` API, migrations
и UI. Секрет доступен только в install-слое, его не надо копировать в контекст.
Штатный managed runtime пока запрещает `build.secrets`: такой способ доступен только
при автономной сборке. Для анонимного registry API и migrations поддерживают
`NPM_REGISTRY_SCOPE` и `NPM_REGISTRY_URL` как build args; не передавайте через них
токен, пароль или URL с userinfo. Registry с авторизацией требует внешней сборки
и доставки образов либо отдельного расширения runtime.
Контексты должны быть без `.env`, `.npmrc`, `.git`, ключей и рабочих данных;
проверьте `.dockerignore` в экспорте. PNPM workspaces с зависимостями за пределами
контекста надо экспортировать целиком и адаптировать Dockerfile.

Команды ниже предназначены оператору или lifecycle портала; сервисы для подготовки
этого рецепта не запускались:

```sh
docker compose -p temp-api-check -f "$API_STACK_RECIPE/compose.yaml" config --quiet
docker compose -p temp-api-check -f "$API_STACK_RECIPE/compose.yaml" build
docker compose -p temp-api-check -f "$API_STACK_RECIPE/compose.yaml" up -d credentials postgres valkey minio mailpit admin-api mobile-api admin-gateway
# Теперь исполнитель определяет опубликованные порты и пишет OUTPUT_DIR/output-bindings.json.
docker compose -p temp-api-check -f "$API_STACK_RECIPE/compose.yaml" run --rm --no-deps migrations
docker compose -p temp-api-check -f "$API_STACK_RECIPE/compose.yaml" up -d --wait --wait-timeout 600 admin-api mobile-api admin-gateway
docker compose -p temp-api-check -f "$API_STACK_RECIPE/compose.yaml" run --rm --no-deps smoke
```

`output-bindings.json` - объект строк URL, минимум `adminUrl` и `filesUrl`.
Адреса определяет владелец установки. Порты по умолчанию публикуются только на loopback;
внешний доступ и правила firewall задает установка. Вызов `down` сохраняет volumes;
удаление данных требует отдельного решения оператора. Сохраните отчет перед очисткой
временного Compose-проекта. Нельзя запускать одновременно несколько миграций одного project.

`credentials.mjs` читает `SECRET_SPEC` (по умолчанию `/config/secret-spec.json`), создает
`SECRETS_DIR/runtime.env` и производные env-файлы. Значения задаются как `literal` либо
`randomHexBytes` (8..64; для паролей используйте 32); необязательный `prefix` удобен
для идентификатора хранилища. Изменение уже созданного значения или отсутствие нового
обязательного ключа приводит к ошибке, а не к смене пароля БД. Производный файл задает
ссылки на ключи runtime или `{ "literal": "value" }`. Имена/значения проверяются перед
записью для безопасного shell source. Произвольные пароли в этот формат не импортируются.
Каталог и read-only env-файлы доступны сервисам проекта через выделенный volume;
он не является границей изоляции между сервисами. Утилита требует root только для
`chown` объявленных volumes. Пути и UID берутся из доверенной конфигурации установки.

`launcher.mjs app COMMAND...` загружает runtime env, ждет файлы, совпадение маркера
с `migrationRevision`, HTTP readiness зависимостей, добавляет объявленные aliases
и URL из bindings. `launcher.mjs migrate COMMAND...` удаляет старый маркер перед
запуском и пишет новый только после exit 0. Полный SHA в `migrationRevision` защищает
новую сборку от старого маркера при обновлении. Сигналы пересылаются дочернему процессу.
`LAUNCHER_CONFIG`, `RUNTIME_ENV`, `MIGRATION_MARKER`, `OUTPUT_BINDINGS`, `WAIT_ATTEMPTS`
позволяют переназначить пути и ограниченное ожидание.
`MIGRATION_REVISION` имеет приоритет над JSON и позволяет передать
`STAND_SHA_MIGRATIONS` через environment приватного compose без изменения экспорта.

`with-env.sh` нужен только образам PostgreSQL/Valkey без Node. Старые application
режимы этого shell launcher заменяются `node /recipe/launcher.mjs app|migrate ...`.
Внешние SQL init scripts и seed остаются в приватном компоненте. Рецепт не создает
bucket/policy, региональные справочники, учетные записи или содержимое БД приложения.

`admin-proxy.mjs` читает `PROXY_CONFIG`, генерирует локальный self-signed сертификат
для всех `certificateHosts` и hostnames из `publicBindings`. При смене этих имен
сертификат обновляется. Автоматическое продление по сроку пока не реализовано;
сертификат выдается на 365 дней. Ключ имеет режим 600. Для UI включите overlay
`compose.admin-web-ui.yaml`, а в `proxy.json.publicBindings` добавьте `adminWebUiUrl`.
Исполнитель обязан записать этот URL в bindings. `/api` и `/api/*` идут в API,
остальные пути в UI. Cookie, заголовки авторизации, HTTP method, query и body
сохраняются; заголовки forwarding берутся от gateway. WebSocket здесь не реализован.
SPA fallback и 404 отсутствующих assets поддерживаются Nginx.

Для UI рядом с уже работающим API используйте `compose.admin-web-ui.existing.yaml`.
Сначала соберите `Dockerfile.admin-web-ui` с immutable image tag, затем задайте
`ADMIN_WEB_UI_IMAGE`, `ADMIN_API_NETWORK`, `ADMIN_API_UPSTREAM=api-alias:3000`,
`ADMIN_WEB_UI_TLS_DIR` (файлы `server.crt` и `server.key`), при необходимости bind IP/port.
Эта конфигурация поднимает только UI и использует DNS alias внешней сети.
Каждой установке нужен свой API alias/network. Cookies одного hostname не разделяются
портами: для одновременных сессий используйте отдельные hostnames или профили браузера.

`smoke.mjs` выполняет только GET-проверки из `SMOKE_CONFIG`: статус, content type,
подстрока, минимальная структура OpenAPI; TLS проверяется по объявленному `caFile`.
Данные ответа, URL с учетными данными и секреты не попадают в отчет.
Всегда создаются `report.md`, `results.json`, `allure-results/` и single-file
`allure-report.html`. Ошибка сборки Allure завершает процесс с кодом 2;
неразобранные падения отмечены `❔` и требуют triage.
Авторизация и продуктовые smoke-сценарии остаются приватными.

`export-test-data.mjs` - общий мост data-module: читает `PORTAL_DATA_INPUT`
(обязателен `format`), проверяет `TEST_DATA_CONFIG.format`, экспортирует только явно
объявленные `environment`, `secretEnvironment` и сертификат в `PORTAL_DATA_OUTPUT`
с режимом 600. Никакого SQL/seed он не выполняет. Образец записи Test-Library
находится в `base-test-data.example.json`. Настоящий data-module обязан адаптировать
свой формат входа и раздельные права выдачи окружения.

Локальная проверка без Docker и внешних сервисов (Node 22+, Allure 3):

```sh
export ALLURE_RESULTS_DIR="$PWD/.validation/allure-results"
node --test --test-reporter ./tests/allure-reporter.mjs tests/credentials.test.mjs tests/routing.test.mjs tests/launcher.test.mjs
allure generate .validation/allure-results --config allurerc.json --output .validation/html
cp .validation/html/index.html .validation/allure-report.html
```

Тесты используют только временные loopback HTTP sockets. Проверяются сохранение
случайных значений и отказ при несовместимом env, отбрасывание shell substitutions,
границы API path, cookie/body/query, spoofed forwarding и ответ 502.
Проверяется также маркер успешной миграции, передача выбранной ревизии, удаление
маркера после ошибки и блокировка API на устаревшем маркере. Тестовые файлы
пишутся только в игнорируемую `.validation/` внутри рецепта.
Статический разбор Compose не заменяет `docker compose config` и runtime-приемку
на экспортированных SHA. Для общего прогона сохраняйте отдельный каталог результатов.
