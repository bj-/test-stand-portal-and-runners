# Локальный портал

В совместной установке launcher поднимает портал с PostgreSQL и управляет
фоновым `stands.worker` на хосте. Installer сам выполняет `agent-init`/`agent-start`; ключи и настройки находятся
в workspace/agent. Docker socket не монтируется в портал. Каталоги приложений
первоначально пусты; настройка — [локальный агент](../docs/local-stand-agent.md).
Команды `agent-status`, `agent-stop`, `agent-start` используют тот же `--workspace`.
Системная служба автозапуска ОС пока не устанавливается.

Укажите часовой пояс хоста в `TZ` в файле `.env` рабочего каталога, например
`TZ=Europe/Moscow`. Портал использует эту зону для полуночной проверки временных
стендов. Значение по умолчанию в Docker Compose — `Etc/UTC`.

Launcher использует `docker-compose.yaml` из корня общего checkout и Python 3.12+
без дополнительных Python-пакетов. Внешний checkout можно выбрать через
`--portal-source PATH`: launcher ничего не клонирует.
Нужен установленный Docker с Compose v2 и запущенным daemon:
Docker Desktop с Linux containers на Windows/macOS или Docker Engine с Compose
plugin на Ubuntu. Установите их заранее обычным способом для своей ОС.
При первой сборке Docker загружает базовые образы и зависимости продукта из сети.

Запускайте команды из корня `test-stand-portal-and-runners`. Workspace должен находиться
**вне исходников комплекта и внешнего портала**. Первый `init` без `--portal-source`
выбирает корень общего checkout с `docker-compose.yaml` и `Dockerfile`. Явно переданный
путь имеет приоритет. Путь сохраняется в marker; повторный `init` без параметра
сохраняет этот источник, последующие команды используют его автоматически.
Повторный параметр должен совпадать с сохранённым.
В нём создаётся пустой `projects.yaml`; клиентская конфигурация из клона не копируется.

Windows PowerShell:

```powershell
python local/portal_local.py --workspace "C:/portal work/demo" init --name demo --port 8080
python local/portal_local.py --workspace "C:/portal work/demo" doctor
python local/portal_local.py --workspace "C:/portal work/demo" up
python local/portal_local.py --workspace "C:/portal work/demo" admin-init
```

Ubuntu и macOS:

```bash
python3 local/portal_local.py --workspace "$HOME/portal work/demo" init --name demo --port 8080
python3 local/portal_local.py --workspace "$HOME/portal work/demo" doctor
python3 local/portal_local.py --workspace "$HOME/portal work/demo" up
python3 local/portal_local.py --workspace "$HOME/portal work/demo" admin-init
```

Откройте <http://127.0.0.1:8080>. `admin-init` создаёт `admin` со случайным паролем
без терминального ввода только при пустой таблице пользователей. Пароль отображается
в обычном терминале только при создании; сохраните его для первого входа. Повтор
сохраняет существующие учётки и не выводит пароль.
После входа можно сменить пароль или оставить как есть; смена доступна позже в профиле.
Для других пользователей `user-add` вызывает штатный интерактивный CLI:
пароль пользователя вводится дважды, минимум 10 символов. По умолчанию создаётся
администратор; доступны `--role admin|tester|developer|viewer` и `--display-name`.
Для интерактивного ввода используйте обычный терминал. Docker Desktop может
запросить доступ к каталогу workspace.

В последующих командах сохраняйте тот же `--workspace`:

| Команда | Действие |
|---|---|
| `doctor` | Проверить файлы установки, Compose v2 и Docker daemon |
| `up` | Собрать и запустить портал (`up -d --build`) |
| `down` | Остановить установку, сохранив данные |
| `status` | Показать контейнеры, включая остановленные |
| `logs --tail 100 --follow` | Смотреть журнал контейнеров |
| `user-add LOGIN` | Создать учётную запись штатным CLI |
| `admin-init` | Создать admin со случайным паролем в пустой базе без TTY; пароль показать один раз |
| `sync` / `sync --project CODE` | Индексировать настроенные результаты штатным CLI |

`init` работает без Docker и сохраняет существующие настройки при повторе.
Имя и порт задаются при первом `init`: порт от 1024 до 65535, имя из строчных
латинских букв, цифр, `_` и `-`, начинается с буквы/цифры, до 40 символов.
Для [установки только портала](../portal/README.md) доступны `init --portal-only`
и параметр `--bind IP`. `init --with-agent` явно выбирает совместную установку.
Если режим не указан, первый `init` создает совместную установку, а при повторе
действует сохраненный режим. Переданный режим не может менять существующую
установку.
Для второго workspace выберите другой порт. К имени Compose добавляется
устойчивый суффикс от пути workspace; итоговое имя записано в `.portal-local.json`.
Управление каталогом без корректного marker запрещено; существующий непустой
чужой каталог не изменяется. Не переносите marker между установками.

Все данные установки находятся вне Git:

```text
workspace/
  .portal-local.json   # идентификатор, исходники портала, имя Compose и порт
  .env                # случайный пароль PostgreSQL и настройки
  projects.yaml       # первоначально projects: {}
  data/postgres/      # данные БД
  data/artifacts/     # артефакты портала
  results/            # результаты (в контейнере /data/results, только чтение)
```

На Unix `.env` создаётся с правами `0600`; на Windows используются права каталога
вашей учётной записи. Не добавляйте workspace в Git и не публикуйте `.env`.
В выводе обычных Compose-команд launcher скрывает значение пароля БД из `.env`;
остальные секреты в журналах автоматически не распознаются. `user-add` передаёт
терминал напрямую штатному CLI для ввода пароля; его вывод не фильтруется.
Launcher берет bind, имя и порт из marker. Для старых установок и по умолчанию
bind равен `127.0.0.1`. Пути закреплены за workspace даже при других значениях
в окружении или `.env`. Из `.env` можно
использовать, например, `BASE_REGISTRY` для доступного реестра базовых образов.
Пароль БД launcher не печатает; его точное значение скрывается в выводе Compose.

Используется только локальный Docker с Linux containers: Unix socket либо локальный
Windows named pipe. Удалённые SSH/TCP contexts отклоняются до обращения к daemon;
выбранный `DOCKER_CONTEXT` имеет приоритет над `DOCKER_HOST`. Системный Docker context
launcher сам не переключает. Для установки отсутствующих зависимостей используйте
[установщик вашей ОС](../installer/README.md).

В совместной установке портал и host-worker используют один workspace. Docker socket не передаётся порталу;
пустой `sync` не создаёт тесты или результаты. Проекты, каталоги и шаблоны
настраиваются отдельно для этой установки.
`down` не удаляет данные; команд сброса или удаления workspace здесь нет.

Проверка launcher без Docker:

```bash
python -m unittest discover -s local -p "test_*.py" -v
```
