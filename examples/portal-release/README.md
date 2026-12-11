# Приемка релиза инфраструктурного Test Portal

Шаблон поднимает кандидата **самого Test Portal**, включая собранный React UI,
на существующем сервере стендов. Код кандидата берется из выбранной ветки, тега
или полного SHA репозитория `stand-platform`, по умолчанию `main`.
Это отдельный стенд со своей PostgreSQL, а не обновление управляющего Portal.
Настройка отдельного проекта описана в [managed-qa](../managed-qa/README.md).

## Состав

- `template.json` - обычный portable v1, без полей UI в словаре шаблона.
- `compose.yaml` - постоянные `postgres` и `portal`, одноразовые `smoke` и `reporter`.
- `seed.py`, `fixture.py`, `workspace_fixture.py`, `script_fixture.py`, `documents/` -
  свежая синтетическая БД, Git-документы, этап и нейтральный пакет скрипта.
  Для версии рецепта 1.1.0 используется Test Portal 0.11.0 или новее.
- `smoke.py` - 11 GET-проверок; `Dockerfile.smoke` - их независимый runner.
- `Dockerfile.report`, `report.mjs`, `allurerc.json` - обязательный Allure 3 single-file.

`portal` собирается из `${CONTEXT_PORTAL}` штатным корневым `Dockerfile` кандидата.
Штатный CMD выполняет `alembic upgrade head` перед запуском API, поэтому стадия
`migrate` пустая. `deploy` ожидает готовности БД/API, затем `seed` создает данные,
`healthcheck` повторяет ожидание готовности. Не заменяйте deploy общим `up -d`:
runner и reporter запускаются только `run --rm --no-deps -T`.

Имена volume/network принадлежат Compose-проекту executor; глобальных имен,
внешних volume, Docker socket и рабочих каталогов установки нет. PostgreSQL
не публикует порт. `baseUrl` получает динамический порт `127.0.0.1` от executor.
Для доступа из браузера на другой машине используйте штатный туннель к серверу.
Рабочие runner/stand-agent не запускаются внутри кандидата, stand instances
и задания не засеваются. Smoke не ставит задания и не вызывает запись API.

## Подключение к управляющему Portal

Рецепт предполагает два Git-источника, доступных штатному агенту стендов:

1. `stand-platform`: полный объединенный репозиторий с `Dockerfile`, `backend/`,
   `frontend/` в корне, компонент `portal`.
2. `portal-release-recipe`: содержимое **этого каталога в корне отдельного Git**,
   компонент `recipe`. `compose.yaml` и `template.json` должны быть в его корне.
   Это отдельная версия рецепта. Для закрепления проверенного SHA измените
   `recipe.default_ref` в шаблоне и зарегистрируйте новую версию шаблона.

Зарегистрируйте источники в каталоге репозиториев агента и в API управляющего
Portal для выбранного проекта `<code>`. Используйте свои Git URL и уже
настроенные Git Server/доступы; секреты рецепту не требуются.
В `POST /api/projects/<code>/stand-repositories` для каждого источника передайте
`key`, `title`, `git_url`, `git_server_id`, `components` (`["portal"]` либо `["recipe"]`).
Ключи должны совпадать с `repository` из шаблона.

Затем `POST /api/projects/<code>/stand-templates`:

```json
{"title":"Test Portal release","spec":"<здесь объект из template.json, не строка>"}
```

Технический компонент задается **отдельно** через
`PATCH /api/projects/<code>/stand-templates/portal-release/1.1.0/wizard-settings`:

```json
{"technical_components":["recipe"],"name_ref_exclusions":["recipe"]}
```

Для preflight (`POST /api/projects/<code>/stand-instances/preflight`) и создания
(`POST /api/projects/<code>/stand-instances`) используйте тело:

```json
{
  "name":"Portal release candidate",
  "template_key":"portal-release",
  "template_version":"1.1.0",
  "target_host":"<зарегистрированный host агента>",
  "profile":"laptop",
  "mode":"permanent",
  "components":{
    "portal":{"repository":"stand-platform","ref":"main"},
    "recipe":{"repository":"portal-release-recipe","ref":"main"}
  },
  "parameters":{},
  "environments":[],
  "ports":{},
  "install_test_data":false
}
```

Замените `portal.ref` на нужную ветку/тег/полный SHA. `recipe.ref` должен
совпадать с `recipe.default_ref` шаблона: технический компонент не допускает
смены ref при создании экземпляра. Для одноразового стенда задайте
`mode: ephemeral` и будущее `expires`
в ISO 8601 с часовым поясом. Последующее удаление выполняйте через штатное
удаление экземпляра Portal: оно удалит только ресурсы этого Compose-проекта.
`install_test_data:false` отключает внешние пакеты проекта; собственный seed
рецепта выполняется всегда. API создания сам ставит штатную сборку в очередь.
Если на машине исчерпан автоматический пул Docker, оператор может указать
свободную локальную подсеть в параметре `network_subnet`. При пустом значении
подсеть по-прежнему выбирает Docker.

## Данные и отчет

В новой БД создаются пользователи `release-admin`, `release-tester`,
`release-developer`, `release-viewer` с паролем `Portal-release-test-only-2026`.
Два открытых тестовых токена из `fixture.py` нужны для GET-проверок ролей;
они принадлежат только этой БД. Проект `release-fixture` содержит один успешный
прогон с результатом и один синтетический закрытый баг. Seed повторяемый,
не удаляет данные и не сбрасывает измененные вручную учетные записи.
Новый экземпляр получает пустой volume; повторная сборка того же экземпляра
сохраняет его БД. Для приемки с гарантированно свежими данными создайте новый
экземпляр. Этот рецепт не предназначен для рабочих данных и доступов.

Smoke проверяет health, HTML UI, список проектов, прогон и его результат,
баги, агрегаты статистики, identity viewer, список пользователей администратора
и запрет этого списка для viewer/гостя. Это приемочный smoke, без браузерной
регрессии, обновления существующей БД и запуска вложенных стендов.
Для приемки в браузере и более подробной проверки API запустите
[наборы API и Web](../portal-self-tests/README.md) в управляющем Portal.
При изменении установщиков или независимых компонентов добавьте Roles.

В `${OUTPUT_DIR}` сохраняются `results.json`, `junit.xml`, `report.md`,
`allure-results/` и стандартный `allure-report.html`. Проверки с падениями
помечаются `❔ не разобрано` до разбора. Runner завершает HTTP-проверки кодом 0,
чтобы reporter обязательно создал HTML; reporter возвращает 1 при падениях,
2 при ошибке генерации. Авария runner немедленно проваливает smoke.
Не запускайте Compose напрямую: контексты, каталог результатов, идентичность
проекта и лимиты задает [executor](../../stands/RUNTIME.md).

Базовые образы и транзитивные зависимости могут меняться; snapshot закрепляет
исходники, а execution.json фиксирует фактические ID образов.

Локальная проверка runner без Docker: `python -m unittest discover -s
examples/portal-release -p test_recipe.py`. Она использует HTTP-сервер в памяти,
проверяет GET/заголовки ролей, неверные ответы, недоступный API и артефакты.
