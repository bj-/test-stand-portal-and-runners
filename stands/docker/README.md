# Docker-стенд

Одна роль запускает переносимый шаблон v1 на локальном Docker Engine с Linux-контейнерами
и Compose v2. Portal и runner не нужны для установки и остановки. Нужны Python 3.12+ и Git.
Исполнитель тот же, что у [`python -m stands`](../README.md). Docker socket не передается
порталу, а удаленный `DOCKER_HOST` не поддерживается.

Из корня поставки выполните команды с собственным `stand.json` из приватного инвентаря
или из [быстрого старта](../../examples/quickstart/README.md):

```sh
python -m stands.docker --config /opt/demo/stand.json check
python -m stands.docker --config /opt/demo/stand.json install
python -m stands.docker --config /opt/demo/stand.json start
python -m stands.docker --config /opt/demo/stand.json ready
python -m stands.docker --config /opt/demo/stand.json status
python -m stands.docker --config /opt/demo/stand.json logs
python -m stands.docker --config /opt/demo/stand.json stop
python -m stands.docker --config /opt/demo/stand.json retry
```

`check` проверяет конфигурацию, шаблон, выбор компонентов и refs без изменений и без Docker.
`install` готовит каталог и frozen snapshot. `start` выполняет сборку, запуск, миграцию,
засев, health и smoke. `ready` проверяет активную версию и запрос к ее `/health`.
`stop` не удаляет контейнеры, данные, историю и артефакты. `retry` использует прежний
snapshot и те же volumes, но создает отдельную попытку с новыми логами и `run_id`.

`update` готовит **новую** сборку с отдельным ID. Успешная сборка становится активной.
При динамических портах предыдущая сборка еще доступна, пока оператор не остановит ее
по `--build-id`; команду можно передать и для `status`, `logs`, `ready`. Для одинакового
фиксированного порта сначала остановите предыдущую сборку. Для отката используйте
`retry --build-id ...` на прежнем снимке после освобождения порта. Перед миграцией
живых данных сохраняйте свой резервный снимок. Новый build не переносит данные из старого.

## Размещение и окружение

- `local` оставляет `127.0.0.1`, адрес доступен с Docker-хоста. Сам шаблон всегда объявляет
  динамическую loopback-публикацию. `server` требует `exposure.bind_ip` и `exposure.advertise_host`.
  Исполнитель разрешает только объявленные output bindings, а DNS/IP публикует в receipt
  для раннеров. Привязку, порт, доступ источников, TLS и сетевой экран настраивает владелец.
- Для отдельных Compose-проектов на одном Linux Engine можно использовать IP docker bridge.
  На разных хостах настройте адрес, действительно доступный машине раннера. На Docker Desktop
  отдельно проверьте маршрут к опубликованному порту. `127.0.0.1` внутри раннера это сам раннер.
- `dev` выбирает ветки или SHA. В `test` и `stage` нужен полный SHA каждого компонента.
  `stage` запускает только образы по digest, без `build` и `up --build`. Используйте уже
  проверенный образ и описывайте совместимость миграций в своем рецепте.
- `builds/<id>/deployment.json` хранит идентификатор, SHA, образы и URL. Этот receipt можно
  передать через CI на другой хост. Рабочий каталог стенда раннеру не нужен.

Рецепт и Dockerfile доверенные. Данные и секреты не входят в Git. Runtime не разрешает
произвольные host-команды, а условия его изоляции описаны [отдельно](../RUNTIME.md).
Текущий протокол `stand-build` портала проверяет loopback URL. Серверная публикация для
независимых раннеров на этом этапе доступна через эту роль, а не через очередь портала.
