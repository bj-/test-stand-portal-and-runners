# Самостоятельный портал

Роль использует предоставленный checkout `test-portal`, его Dockerfile и Compose.
Ветка `dev` относится к разработке комплекта. Код, схема и очередь портала здесь не
изменяются. Нужны Python 3.12+, Docker Compose v2 и локальный Linux daemon.
`install` создаёт файлы без Docker; запуск Docker выполняется отдельно.

```sh
python portal/portal.py --workspace /opt/demo/portal --portal-source /opt/src/test-portal install --port 8080
python portal/portal.py --workspace /opt/demo/portal check
python portal/portal.py --workspace /opt/demo/portal start
python portal/portal.py --workspace /opt/demo/portal admin-init
python portal/portal.py --workspace /opt/demo/portal status
python portal/portal.py --workspace /opt/demo/portal logs --tail 100
python portal/portal.py --workspace /opt/demo/portal update
python portal/portal.py --workspace /opt/demo/portal stop
```

`start` и `update` собирают предоставленный checkout и выполняют `compose up -d
--build`; Git fetch/checkout не выполняется. Обновление предоставленных исходников — явное
действие оператора. `stop` сохраняет PostgreSQL, артефакты и учётные записи.
Повтор `install` сохраняет пароль, имя, порт и bind. `admin-init` создаёт
admin/admin только при пустой базе пользователей; смените пароль до публикации.

Workspace находится вне Git checkout; он владеет PostgreSQL, projects.yaml,
артефактами и results. Compose-проект изолирован именем и хешем пути. По умолчанию
порт опубликован на `127.0.0.1`. При разнесении задайте при первом `install`
`--bind 0.0.0.0` либо конкретный IP. Для удалённого worker нужен HTTPS origin
(например reverse proxy с TLS); удалённый HTTP текущий worker отвергает.
PostgreSQL наружу не публикуется. Docker socket в портал не монтируется.

## Регистрация удалённого исполнителя

```sh
python portal/portal.py --workspace /opt/demo/portal configure-host --host demo-host
# Отредактируйте /opt/demo/portal/agent/hosts.json: разрешённые repository refs,
# диапазон портов и параметры host; локальные mirrors принадлежат порталу.
python portal/portal.py --workspace /opt/demo/portal start
python portal/portal.py --workspace /opt/demo/portal register-host --host demo-host
```

`configure-host` работает без Docker, создаёт registry, read-only mounts и
приватный `agent/demo-host.token`; повтор сохраняет существующие настройки и
токен. `register-host` вызывает штатный `portal.cli stand-agent provision` и
сохраняет привязку токена к host. После изменения registry перезапускайте портал.
Перенесите **только token** по защищённому каналу на выбранный worker host и
используйте [его configure](../agents/stand-worker/README.md). Общие каталоги
между порталами и исполнителями не нужны. Регистрация не запускает worker.
Существующий ключ с несовместимой привязкой не заменяется автоматически.

`local/portal_local.py`, `deploy.ps1` и `deploy.sh` сохраняют старые команды.
Общий bootstrap поддерживает `--portal-only` (Bash) / `-PortalOnly` (PowerShell):
устанавливает зависимости и портал, проверяет health, выполняет admin-init,
пропускает agent-init/start. Без флага сохранён прежний совместный запуск.
`--plan`/`--dry-run` и `--check` (PowerShell: `-Plan`/`-CheckOnly`) остаются
режимами без изменений установки; check может обращаться к Docker для проверки.

Портал по-прежнему выдаёт `stand-build` через `stand-template-v1`. API/Web/mobile/
load runners запускаются через CLI/CI; расширение очереди портала — отдельный этап.
Проверки роли используют doubles; фактическая Docker-установка, TLS и разнесённые
хосты требуют отдельной интеграционной приёмки.
