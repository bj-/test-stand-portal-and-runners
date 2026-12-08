# Внешняя конфигурация установки

Код портала, исполнителей, сборки и обновления берется из этого репозитория.
Манифест установки, секреты, клоны приложений, данные и результаты остаются
на хосте вне кода. `site.py` работает и с локальным Docker Compose на Windows,
и с доверенными Linux-профилями для существующей установки.

## Подключение

Скопируйте [site.example.json](site.example.json) во внешний каталог. Подготовьте
`portal.env` с паролем PostgreSQL, `projects.yaml` и каталоги данных. Укажите
абсолютные пути к ресурсам вне этого каталога, остальные пути относительны к
манифесту. В примере пароль не хранится. Этот файл читается как данные, без shell.

```bash
python3 deployment/site/site.py --config /srv/example/site.json portal plan config --quiet
python3 deployment/site/site.py --config /srv/example/site.json portal compose config --quiet
python3 deployment/site/site.py --config /srv/example/site.json portal compose up -d --build
```

`plan` не вызывает Docker и не выводит значения переменных. `compose` передает
явные Compose-файлы и env-файлы из профиля. `@platform/` выбирает файл из
активной ревизии портала. Нейтральная учебная установка также работает через
[deploy.sh / deploy.ps1](../../DEPLOY.md) без клиентских репозиториев.

## Существующий хост

- `portal agent <роль>` загружает `env_files`, `environment`, `paths` и `from_env`
  роли. Значения секретов остаются в окружении дочернего процесса. Для Appium
  и клиентских импортов задаются локальные `actions` как argv без неявного shell.
- `portal backup` делает новый `pg_dump` во внешний каталог. Пустая или
  прерванная копия не становится файлом резервной копии. Политика хранения
  задается на хосте. `portal sync` обновляет настроенные клоны по HTTPS/SSH с
  учетными данными Git хоста и пересчитывает индекс. Пароли в Git URL запрещены.
- `dev build` берет указанные локальные ветки, теги, кешированные
  `refs/remotes/origin/*` или полный SHA, не переключает клоны и не ходит в сеть.
  `build.components` задает `id`, `repository`, `ref`, `image`, при необходимости
  `build_args`, `target`, `patch_context`. `build.metadata` задает путь к
  `*.build.json`. Обновлять кеш источников нужно отдельным действием на хосте.
- `dev deploy` поднимает заданные `infrastructure`, запускает `migration`, затем
  `services`. `dev info` сохраняет JSON из `info.services` и явно заданных
  `info.probes` во внешний `info.output`. Уже управляемые стенды по-прежнему
  собираются через версионированные шаблоны и штатный worker.
- `proxy renew-tls` работает с существующим CA из `tls.ca_certificate` и
  `tls.ca_key`, выпускает leaf для `tls.names` в `tls.output_directory` и при
  необходимости перезагружает `tls.reload_service`. CA не создается и не меняется.

## Состояние старых Compose-стендов

Для неуправляемых Compose-стендов опциональный `legacy_power.py` позволяет
хостовому адаптеру писать свежий файл `power_state_file` через `publish()` и
выполнять `pause` / `resume` через `change()`. Оба вызова получают локальную
команду Docker и точное имя установленного Compose-проекта. Адаптер запускается
на хосте, файловое наблюдение подключается к порталу только на чтение. Доступ к
Docker из API портала не требуется.

CLI запускается на Linux-хосте с доступом к Docker:

```bash
python3 deployment/site/legacy_power.py --project legacy-example --state-file /srv/example/power.json observe
python3 deployment/site/legacy_power.py --project legacy-example --state-file /srv/example/power.json --project-directory /srv/example --env-file /srv/example/stand.env --compose-file /srv/example/compose.yaml start
```

Флаги передаются перед действием: `observe`, `start`, `stop`, `pause`, `resume`.
`--env-file` и `--compose-file` можно повторять. `--docker` задаёт исполняемый
файл Docker (по умолчанию `docker`). `--state-file` принимает абсолютный путь
или путь относительно текущего каталога; родительский каталог должен существовать.
`observe` публикует текущее состояние или `null`, если Docker не подтвердил его.
После каждой операции, включая ошибку, публикуется итоговое наблюдение.

`start` и `stop` требуют явные Compose-файлы и непустой набор существующих
контейнеров с точной меткой проекта. Набор сверяется с выбранной Compose-
конфигурацией до и после операции. Смешанное или приостановленное состояние
отклоняется до изменения. Одноразовые контейнеры исключаются. Используются
`docker compose --project-name NAME ... start --wait --wait-timeout 60` и `stop`;
создание и удаление контейнеров не вызываются. Таймаут команды — 120 секунд.
Ошибка Docker или неподтверждённый результат дают ненулевой код выхода.
Пауза и продолжение используют существующие `change()` и проверку наблюдения.

## Обновление портала

Для Linux используйте [установщик службы updater](../../updater/INSTALL.md).
Он передает `TEST_STANDS_SITE` публичной обертке `portal.sh`. Обертка берет base
Compose из текущего кандидата и использует неизмененный внешний конфиг.
`active_release` должен совпадать с `current.env` в `--work-dir` updater, а
`--health-url` - с адресом портала. При существующей установке не меняйте
Compose project name, базу, пути и список рабочих агентов одновременно с
переключением источника обновлений.
