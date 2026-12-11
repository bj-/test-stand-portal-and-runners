# Контракты v1

Роли обмениваются версиями в JSON. Источник доверия к конфигурации — оператор
установки. Инвентарь не отправляет команды на хосты, а CI не передает команды
через событие. Существующий `stand-template-v1` остается совместимым.

| Формат | Где смотреть | Назначение |
| --- | --- | --- |
| Инвентарь | [пример](../examples/config-repo/inventory.json), `contracts.inventory` | Хосты, роли, окружения, ссылки на секреты |
| Шаблон, запрос, каталог и snapshot v1 | [stands](../stands/README.md), `stands.stand` | Git SHA, компоненты, параметры, зависимости и жизненный цикл |
| Конфиг Docker-установки | [пример](../examples/config-repo/stand-dev.json), `stands.docker.role` | Target, workspace, профиль, публикация и версия конфигурации |
| `deployment.json` | [Docker](../stands/docker/README.md), `stands.docker.role` | Статус, `build_id`, `run_id`, URL, snapshot refs и образы |
| Нормализованное событие | [агент](../agents/events/README.md), `agents/events/role.py` | `schema_version`, `delivery_id`, `repository`, `ref`, `sha`; решение маршрутизации хранится на агенте |
| Прогон и результат | [runners](../runners/README.md), `runners.runner` | `run_id`, build context, статус, проверки и файлы артефактов |

Контракт образа адаптера: входные переменные `RUN_TARGET`, `RUN_ID`, `RUN_OPTIONS` и
`RUN_OUTPUT`; адаптер пишет `checks.json` с `checks: [{name, passed, duration, message}]`
и необязательным `metrics`. `duration` в секундах, итоговый код 0/1/2. Общий драйвер
пишет JUnit и Allure, не подставляя shell. Дополнительные файлы остаются рядом.
