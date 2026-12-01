# Агент событий

Независимая роль на Python 3.12+ (только stdlib) и Git. Роль принимает события CI
и читает refs зарегистрированных Git-источников. Оба входа используют одну очередь
SQLite и один исполнитель. Нагрузочные действия не поддерживаются.

## Установка и жизненный цикл

Скопируйте `role.py` в собственный каталог установки. Создайте конфигурацию по
`config.example.json` вне checkout; пути `state_dir` и `secret_file` разрешаются
относительно файла конфигурации. `repositories.*.source` задайте абсолютным локальным
путём или доверенным URL. Относительные Git-источники не используйте. В отдельном
файле храните Bearer-токен длиной от 16 ASCII-символов без пробелов. Ограничьте
права на конфигурацию, секрет и каталог состояния учётной записью роли.

```text
python agents/events/role.py --config /installation/events.json install
python agents/events/role.py --config /installation/events.json check
python agents/events/role.py --config /installation/events.json serve
python agents/events/role.py --config /installation/events.json stop
```

`install` и `check` проверяют конфигурацию, секрет и наличие Git. Только `install`
создает каталог состояния и таблицы, не сбрасывая существующие задания. `check`
не пишет в workspace, не обращается к Git и не запускает hooks. `serve` работает в foreground; используйте supervisor или
службу ОС для фонового запуска. Повторный worker той же установки отклоняется
файловой блокировкой. `stop` записывает запрос остановки; текущий hook завершается
или достигает `hook_timeout`, затем listener закрывается. Следующий `serve`
снимает прежний запрос остановки. Ctrl+C также закрывает listener.

Для обновления остановите процесс, замените `role.py` и выполните `update`, затем
`serve`. `update` выполняет те же проверки и сохраняет SQLite, секрет и логи.
Перед заменой кода сохраните резервную копию каталога состояния при остановленном
агенте. Автоматического скачивания кода и автоматического повтора заданий нет.

## HTTP

`GET /healthz` возвращает `200 {"status":"ok"}` без аутентификации и подтверждает
доступность listener. Остальные ручки требуют `Authorization: Bearer <token>`.
Секрет читается из отдельного файла при каждом запросе. Для внешнего доступа
поставьте TLS reverse proxy; встроенный сервер принимает HTTP.

`POST /v1/events` принимает JSON размером до 16384 байт, только эти поля:

```json
{"schema_version":1,"delivery_id":"ci-001","repository":"demo","ref":"refs/heads/main","sha":"0123456789abcdef0123456789abcdef01234567"}
```

Ответ: `202 {"job_id":"...","duplicate":false}`. Повтор возвращает прежний
идентификатор и `duplicate:true`. Неизвестное поле, репозиторий, некорректный ref,
SHA или исключённый фильтром ref даёт 400; повтор delivery_id с другим содержимым
также даёт 400. Нет токена или токен неверен — 401. `repository`, `delivery_id`,
`target`, `profile` — ASCII-идентификаторы до 128 символов: первая буква/цифра,
далее буквы/цифры/`_.-`. Ref — полный ASCII `refs/heads/...` или `refs/tags/...`,
SHA — 40 hex. HTTP принимает заявленный CI SHA; не проверяет его существование
в Git. Получение кода и проверка нужного снимка — обязанность доверенного hook.

`GET /v1/jobs/JOB_ID` возвращает событие, источник, времена, статус, `retry_of`
и краткую ошибку; неизвестное задание даёт 404.

## Наблюдение, исполнение и повтор

```text
python agents/events/role.py --config /installation/events.json poll
python agents/events/role.py --config /installation/events.json status
python agents/events/role.py --config /installation/events.json status JOB_ID
python agents/events/role.py --config /installation/events.json run JOB_ID
python agents/events/role.py --config /installation/events.json retry JOB_ID
```

`poll` выполняет только `git ls-remote` и ставит задания в очередь. `watch.mode=all`
читает все зарегистрированные источники; `selected` читает `watch.repositories`.
Для обоих режимов `branches` и `tags` — glob-фильтры коротких имён; пустой или
отсутствующий список исключает соответствующий тип. Аннотированные теги
разрешаются в peeled SHA. Источник нельзя передать в событии. Git не получает
интерактивного ввода; глобальная и системная Git-конфигурации отключены.

`poll_interval=0` отключает периодический опрос в `serve`. Положительное число
задаёт секунды между опросами. Ошибка одного опроса не запускает задания для
непрочитанных refs и выводит диагностическое сообщение в stderr.

`run JOB_ID` синхронно исполняет одно queued-задание; `run` без идентификатора —
следующее задание. `serve` исполняет очередь последовательно. Успех — `succeeded`,
ошибка hook или timeout — `failed`. После аварии прежнее `running` становится
`interrupted` при следующем захвате worker-блокировки; автоматического повтора нет.
Для CLI коды выхода: 0 — успешная операция, 1 — failed/interrupted результат,
2 — ошибка конфигурации или операции. Отсутствие queued-заданий возвращает `null`.

Дедупликация долговечна: delivery_id и канонический ключ
`repository + SHA + action + target + profile` сохраняются в SQLite. Поэтому
событие CI и событие Git одного снимка возвращают один job_id, включая неуспех.
Ref не входит в ключ: два ref одного снимка также объединяются.
`retry JOB_ID` для завершённого задания создаёт новую queued-попытку с новым
job_id и ссылкой `retry_of`; запуск — отдельной командой `run` или worker.
Результаты попыток и логи не перезаписываются.

## Контракт доверенных hooks

`hooks.build`, `hooks.ready`, `hooks.test` — непустые массивы literal argv с
абсолютным путём к исполняемому файлу первым элементом. Shell и подстановка
параметров не используются. Hook нельзя передать через событие. Рабочий каталог —
`state_dir`; используйте абсолютные пути к скриптам. `build` запускает build;
`test` запускает ready, затем test; `build-and-test` запускает build, ready, test.
Первый ненулевой exit code или timeout останавливает цепочку. Hook ready обязан
проверять готовность нужного стенда и вернуть 0 только после успешной проверки.

Окружение состоит из заданного `environment` (и Windows `SystemRoot`) и:

| Переменная | Значение |
| --- | --- |
| `STAND_EVENT_JOB_ID` | Идентификатор текущей попытки |
| `STAND_EVENT_SHA` | Нормализованный lower-case SHA |
| `STAND_EVENT_REF` | Полный ref первого канонического события |
| `STAND_EVENT_REPOSITORY` | Зарегистрированный идентификатор репозитория |
| `STAND_EVENT_TARGET` | Стенд из серверной конфигурации |
| `STAND_EVENT_PROFILE` | Профиль конфигурации, по умолчанию `default` |
| `STAND_EVENT_ACTION` | `build`, `test` или `build-and-test` |

Hooks выполняются с текущей доверенной конфигурацией установки; повтор сохраняет
исходные action/target/profile/SHA/ref. Stdout и stderr каждого этапа пишутся
в `state_dir/logs/JOB_ID-STAGE.log`. Секрет HTTP не передаётся hook через
окружение. Не помещайте секреты в argv или вывод hooks.

## Проверка

`python -m unittest discover -s agents/events/tests -v` проверяет локальные
временные Git-источники, loopback HTTP и исполнение нейтральных Python hooks.
При необходимости задайте `EVENTS_TEST_TMP` для размещения временных файлов.
