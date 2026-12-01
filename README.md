# Test Stand, Portal and Runners

Открытый комплект для Docker-окружений `dev`, `test` и `stage`. Портал, стенд,
раннеры, агент событий и наблюдаемость устанавливаются по ролям. Их можно собрать
на одной машине или разнести по хостам. Лицензия комплекта — [Apache-2.0](LICENSE).

## Быстрый старт

- [Учебный стенд без портала](examples/quickstart/README.md) разворачивает нейтральное
  приложение с API, Web, миграцией, засевом и readiness.
- [Совместимая общая установка](DEPLOY.md) через `deploy.ps1` / `deploy.sh` поднимает
  портал, его worker и учебный пример. Нужен предоставленный checkout `test-portal`.
- [Шаблон приватной конфигурации](examples/config-repo/README.md) показывает размещение
  ролей, профили, источники Git, адреса раннеров и ссылки на секреты.

## Роли

| Роль | Для чего нужна |
| --- | --- |
| [Портал](portal/README.md) | Отдельный checkout `test-portal` и собственный PostgreSQL. Worker необязателен. |
| [Docker-стенд](stands/docker/README.md) | Профили local/server, снимки SHA, повтор по снимку, продвижение в stage по digest. |
| [Stand-worker](agents/stand-worker/README.md) | Исполняет `stand-build` по ключу хоста и возвращает артефакты в портал. |
| [API, Web, mobile, load](runners/README.md) | Независимые CLI/CI-прогоны. Playwright, Appium, k6 и JMeter. Общие JUnit, Allure и `run_id`. |
| [Агент событий](agents/events/README.md) | CI и Git watcher. Один набор правил, дедупликация и функциональный прогон после готовности. |
| [Наблюдаемость](observability/README.md) | Опциональные Grafana, Prometheus TSDB, Loki и Alloy. Метрики и журналы по `run_id`. |

Очередь портала сохраняет сборку `stand-build`; новые тестовые раннеры работают
через CLI/CI. Исходники и лицензия портала остаются в отдельном `test-portal`.
Расширение очереди портала и два сценария Kubernetes описаны в [плане](docs/plan.md)
как следующие работы.

## Требования и разработка

Python 3.12+, Git и локальный Docker Engine с Linux-контейнерами и Compose v2.
Для Windows/macOS обычно используется Docker Desktop, для Ubuntu — Docker Engine
с Compose plugin. Совместимые [установщики](installer/README.md) подготавливают
зависимости для полной установки. Матрицу фактически проверенных вариантов смотрите
в [приемке Docker-этапа](docs/DOCKER-ACCEPTANCE.md) и [статусе](docs/STATUS.md).

Для разработки комплекта используйте ветку `dev`. Установка из checkout и
проверка реакции на новую ревизию Git не требуют выпуска релиза. Команды сборки,
проверки и обновления находятся в инструкциях конкретной роли.

[Контракты v1](contracts/README.md) описывают форматы конфигурации, события, снимка
компонентов и результата. Прежние launcher `local/`, CLI `python -m stands`,
[template-demo](examples/template-demo/README.md) и
[HTTP smoke](examples/http-smoke/README.md) сохранены.

Клиентские адреса, репозитории приложений, учетные данные, сертификаты, резервные
копии и результаты прогонов не входят в поставку.
