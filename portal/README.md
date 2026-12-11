# Самостоятельный портал

Роль использует Dockerfile и Compose из корня комплекта. Для внешних совместимых
исходников передайте `--portal-source PATH` перед командой `install`.
При повторе без этого параметра используется сохраненный путь. Нужны Python 3.12+,
Docker Compose v2 и локальный Docker daemon с Linux containers.
`install` создает только файлы портала без Docker и без локального worker.

```sh
python portal/portal.py --workspace /opt/demo/portal install --port 8080
python portal/portal.py --workspace /opt/demo/portal check
python portal/portal.py --workspace /opt/demo/portal start
python installer/wait_health.py --workspace /opt/demo/portal
python portal/portal.py --workspace /opt/demo/portal admin-init
python portal/portal.py --workspace /opt/demo/portal status
python portal/portal.py --workspace /opt/demo/portal logs --tail 100
python portal/portal.py --workspace /opt/demo/portal update
python portal/portal.py --workspace /opt/demo/portal stop
```

`start` и `update` выполняют `docker compose up -d --build` из сохраненного
checkout. Git fetch и checkout не выполняются: оператор сам выбирает и обновляет
ревизию в этом каталоге. Для установки под управлением штатного обновлятора
используйте [процедуру выпуска и обновления](../docs/releasing.md).
`stop` сохраняет PostgreSQL, артефакты и учетные записи, не останавливая отдельный
worker. Повтор `install` сохраняет настройки, включая пароль БД, имя, порт и bind.
`admin-init` создает `admin` только при пустой базе пользователей. CLI выводит
случайный пароль только при создании. Сохраните его для первого входа.

Workspace находится вне Git checkout; он владеет PostgreSQL, projects.yaml,
артефактами и results. Compose-проект изолирован именем и хешем пути. По умолчанию
порт опубликован на `127.0.0.1`. При разнесении задайте при первом `install`
`--bind 0.0.0.0` либо конкретный IP. Для удалённого worker нужен HTTPS origin
(например reverse proxy с TLS); удалённый HTTP текущий worker отвергает.
При доступе пользователей через HTTPS задайте `PORTAL_COOKIE_SECURE=true`
в `.env` этого workspace.
PostgreSQL наружу не публикуется. Docker socket в портал не монтируется.

## Регистрация удалённого исполнителя

```sh
python portal/portal.py --workspace /opt/demo/portal configure-host --host demo-host
# Отредактируйте /opt/demo/portal/agent/hosts.json: разрешённые repository refs,
# диапазон портов и параметры host; пути зеркал видны порталу под /stand-mirrors.
python portal/portal.py --workspace /opt/demo/portal start
python installer/wait_health.py --workspace /opt/demo/portal
python portal/portal.py --workspace /opt/demo/portal register-host --host demo-host
```

`configure-host` работает без Docker, создаёт registry, read-only mounts и
приватный `agent/demo-host.token`; повтор сохраняет существующие настройки и
токен. `register-host` вызывает штатный `portal.cli stand-agent provision` и
сохраняет привязку токена к host. Запуск или повторный `start` подключает новый
Compose override к порталу. Для веток из origin установите `ref_source: "origin"`
в записи хоста и используйте тот же источник refs на worker.
Перенесите **только token** по защищённому каналу на выбранный worker host и
используйте [его configure](../agents/stand-worker/README.md). Общие каталоги
между порталами и исполнителями не нужны. Регистрация не запускает worker.
Существующий ключ с несовместимой привязкой не заменяется автоматически.

[Bootstrap для вашей ОС](../installer/README.md) устанавливает зависимости
и портал, проверяет health и выполняет `admin-init`. С `--portal-only` (Bash)
или `-PortalOnly` (PowerShell) он пропускает `agent-init` и `agent-start`.
При повторе используйте тот же режим. Workspace старой совместной установки
без флага обновляется прежним способом. Для установки только портала рядом с ним
выберите новый workspace и другой порт. Самостоятельный worker при этом
получает свой каталог. `deploy.ps1` и `deploy.sh` по-прежнему запускают
совместную установку и учебный пример.

Портал по-прежнему выдаёт `stand-build` через `stand-template-v1`. API/Web/mobile/
load runners запускаются через CLI/CI; расширение очереди портала — отдельный этап.
Проверки роли используют doubles; фактическая Docker-установка, TLS и разнесённые
хосты требуют отдельной интеграционной приёмки.
