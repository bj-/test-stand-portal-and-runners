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

## Обновление портала

Для Linux используйте [установщик службы updater](../../updater/INSTALL.md).
Он передает `TEST_STANDS_SITE` публичной обертке `portal.sh`. Обертка берет base
Compose из текущего кандидата и использует неизмененный внешний конфиг.
`active_release` должен совпадать с `current.env` в `--work-dir` updater, а
`--health-url` - с адресом портала. При существующей установке не меняйте
Compose project name, базу, пути и список рабочих агентов одновременно с
переключением источника обновлений.
