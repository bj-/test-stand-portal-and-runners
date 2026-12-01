# Быстрый старт без портала

Учебный сервис не обращается к чужим системам. В нем есть HTML, API, SQLite с
миграцией и засевом, readiness и метрики процесса. Не нужны конфигурация другого
проекта, Git remote, пароль или checkout портала. Нужны Docker, Python 3.12+ и Git.

```sh
python examples/quickstart/demo.py --workspace /tmp/stand-demo up --temporary
python examples/quickstart/demo.py --workspace /tmp/stand-demo status
python examples/quickstart/demo.py --workspace /tmp/stand-demo stop
```

Выберите свой workspace вне checkout. Под Windows используйте, например,
`C:/stand-lab/demo`. Команда `up` выдает URL и путь к receipt. По умолчанию URL
привязан к loopback хоста, данные сохраняются при `stop`. Успешный повтор `up`
проверяет существующую сборку, для повторного запуска после stop используйте
`python -m stands.docker --config <workspace>/stand-dev.json retry`.

## Отдельный проект раннера

На Linux с локальным Engine выберите адрес его bridge и свободный порт. Это два
разных адресных пространства, хотя Docker один. Значение `gateway` подставьте
своим приватным адресом, доступным из контейнеров и с хоста:

```sh
gateway=$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')
python examples/quickstart/demo.py --workspace /tmp/stand-split up --temporary \
  --bind "$gateway" --advertise-host "$gateway" --port 18080
python -m runners --config /tmp/stand-split/runners-api.json install
python -m runners --config /tmp/stand-split/runners-api.json run \
  --deployment /tmp/stand-split/stand-dev/builds/initial/deployment.json
```

Web использует ту же сборку и свой `runners-web.json`. Для mobile укажите
адрес реального или учебного Appium в `runners-mobile.json`. В `runners-k6.json`
и `runners-jmeter.json` укажите точный адрес стенда, если он изменился. Запускайте
нагрузку отдельно с `--confirm-target http://<gateway>:18080`. Для профиля Grafana,
логов и результатов движков используйте [наблюдаемость](../../observability/README.md).

## События и продвижение сборки

- `configure` создает нейтральные dev/test настройки без Docker. Фиксирует SHA для
  test. Для локальной имитации stage передайте `--stage-image registry/name@sha256:...`
  с ранее проверенным образом. Во всех трех профилях `check`, `install`, `start`
  выполняются через [Docker-роль](../../stands/docker/README.md).
- [Агент событий](../../agents/events/README.md) читает разрешенную ветку `dev` и
  принимает ее SHA из CI. В своем приватном конфиге используйте `event_hook.py`
  с `--stand-config`, `--runner-config` и действиями `build`, `ready`, `test`.
  Для этого примера используйте динамические порты: отдельная сборка не блокирует
  текущий порт. Агент запускает API или Web только после готовности нужного SHA.
  Пример не скачивает релизы и не обновляет сам пакет по событию.
- [Полная установка](../../DEPLOY.md) принимает предоставленный checkout портала.
  Разделение ролей, ключи и независимые зеркала описаны у [портала](../../portal/README.md)
  и [stand-worker](../../agents/stand-worker/README.md).
