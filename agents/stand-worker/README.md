# Независимый host stand-worker

Исполнитель запускается на хосте с Python 3.12+, Git и Docker Compose v2. Портал
устанавливать на этот хост не требуется. Используется существующий `stands.worker`:
`stand-template-v1`, host-bound token, heartbeat, snapshot, stages и загрузка
артефактов через HTTP API сохраняются.

Сначала [зарегистрируйте host на портале](../../portal/README.md) и перенесите
только его token. Каталог установки должен быть приватным, вне всех checkout.
На Unix файлы создаются с правами 0600, каталоги с 0700; на Windows ограничьте ACL
каталога своей учётной записью. Адреса ниже — нейтральные примеры.

```sh
python agents/stand-worker/worker.py --workspace /opt/demo/worker configure --portal-url https://portal.example.invalid --host demo-host --token-file /secure/demo-host.token --catalogs /secure/catalogs.json
python agents/stand-worker/worker.py --workspace /opt/demo/worker check
python agents/stand-worker/worker.py --workspace /opt/demo/worker start
```

`start` работает в foreground, подходит для системного supervisor. Для встроенного
управляемого процесса используйте `start --background`; повторный запуск защищён
тем же lock. `status` показывает lock и heartbeat, `stop` отправляет кооперативный
запрос с run_id и ожидает освобождения lock; чужой PID не уничтожается. При
долгой операции stop может потребовать повторной проверки status. Журнал фонового
процесса находится в `agent/agent.log`; foreground пишет в терминал.

`configure` копирует token в `agent/token` и создаёт отдельные `agent/config.json`,
`agent/work`, `agent/refs`. Повтор с теми же параметрами сохраняет файлы; другие
параметры не затирают установку. `check` проверяет конфигурацию и token без сетевых
обращений и запуска Docker. `--fetch` при configure явно разрешает fetch refs.
Без него используются только существующие локальные refs.

Новая временная установка может указать `--temporary`, чтобы имена ее Compose-проектов
начинались с `temp-`. Для обновления проверьте новую ревизию комплекта и выполните
`stop`, `check`, `start` с прежним рабочим каталогом, не перенося ключ и результаты.
Управляемый `stand-build` по умолчанию публикует адрес на loopback исполнителя.
Существующая настройка `publish_ip` сохраняет публикацию зарезервированных портов
на согласованный с порталом частный IPv4. Отдельный DNS/IP для выдачи раннерам
доступен через самостоятельную Docker-роль.

`--catalogs` — JSON mapping кода проекта на catalog с schema_version 1 и массивом
repositories. Каждый repository содержит id, абсолютный path и массив components;
формат тот же, что у `stands.worker`. Клоны и refs на каждом worker хосте свои;
можно хранить их в `agent/refs`. Пути host-каталога портала не переносятся.
Без catalogs конфигурация валидна для первичной проверки, но сборки проектов
нужно разрешить собственными каталогами до начала обработки очереди.

Управление порталом и worker раздельное: остановка портала не останавливает
независимый worker. Общая установка старого launcher по-прежнему управляет своим
локальным worker. Реальная совместная и разнесённая установка, отмена и загрузка
артефактов должны пройти Docker-приёмку; unit-проверки этого не доказывают.
